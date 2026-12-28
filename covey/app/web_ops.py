"""网页上发来的操作怎么执行 (docs/web.md, COVEY_WEB=1): ``Ops.run`` does one operation of the page's outbox (core/web_sync.py
KINDS) as the owner's own and says (state, message) for the ack.

- ``say``: the words are the owner's, in the topic: a running task takes them as a supplement (app/steering.py deliver_steer, as
  app/butler.py supplement does), else they are queued as the topic's next turn (app/triage.py ``correct`` does the same: alias the message
  ``web-<op_id>`` to the topic, event_context, append_history, enqueue_chat_job). To a topic that waits for the owner's answer the words
  are taken as a message in its thread is in Feishu (app/interaction.py _interactive_command): with one question waiting they are its
  answer, written (``answer_0``, through the question's own submit path); with several waiting, or one the project's lead holds, they are
  refused, to be answered on the question, and the question is never closed by them (a 补充说明 alone, the page's handiest box,
  would close the question). To the butler's key (core/butler.py butler_topic_id) the words are a message the owner wrote at the top level of
  the private chat: ``hear`` (app/unified.py web_message) takes it through the entry of a Feishu message, access, the duplicate check,
  the extensions and the butler, so the butler answers, opens a topic or hands on as ever. The message id ``web-<op_id>`` is no Feishu
  message: nothing quotes it, replies in its thread or reacts on it (core/topics.py context_for_topic gives the turn no reply target,
  core/placement.py quiet and ``marked``); the butler's words are new top-level messages.
  To a project's lead (core/projects.py lead_record; COVEY_PROJECTS=1) the words are the owner's quoted reply to the project card: the lead's
  topic is spoken to as any (a running turn takes them as a supplement), the project's own word wake-ups aside; a project that is over, or
  a lead that cannot be read, is ``failed``. In the room, one picked alone with no integrator or quote is whom the words go to, whatever
  the topic_key (``aimed``).
- ``forget``: one entry of a project's memory is voided as 删 on the project card does it (core/project_memory.py delete); ``done`` says 已作废 with
  the start of its text, an entry that is not there is ``failed``.
- ``seen``: the topic's latest result is marked as seen, as the owner's read receipt in Feishu does (core/topic_seen.py record_reads), so
  the board, the Pins and 手上的事 and the next push (``unseen`` false) follow. Asked again it says done and writes nothing.
- ``answer``: the question's own submit path (app/questions.py submit_answer) with the fields of app/answers.py answer_fields as the owner's
  own answer (``owner``: a question without options takes the text written, ``{"skip": true}`` is 不回答此题, and with ``note`` a question
  left out is 不回答此题, as 提交回答 has it since v29). ``skip`` true, and ``ask`` true from a page before v29: the ``note`` alone, which it
  requires. 不处理 beside 提交回答 (cards/question_cards.py aside_offered) by its own path (app/questions.py): ``aside`` true, and
  ``restore`` true is its 撤销. A question that no longer waits (``settled``):
  the same answer it has is ``done`` and sent nothing; any other is ``failed`` saying who closed it and how (you, the lead, a newer
  question, maintenance, a stop or a switch) and what to do now.
- ``stop``: the topic's task stops as a click on its card's 停止 does: forwarded to its task runner when it has one (app/runner_ipc.py), else
  stopped here (app/task_controls.py cancel_reply_job_from_card), as app/butler_tracks.py Tracks.stop does. A question the topic waits on is
  closed too, as a project's lead stops a member topic (app/binding.py retire_open_questions: cancelled with the reason ``web_stop``, the
  turn waiting on it cancelled); a topic with neither is ``failed``.
- ``reopen``: a project that is folded away or paused opens again by the path the owner's own turn takes (app/project_loop.py reopen).
- ``settings``: one change on the page's 设置 (app/web_settings.py ``change``: a row of 新话题 or 管家, 记住的工作区's 移除, a workspace's
  用途, 脱敏's switches and terms (many at once), a group's 停用 / 启用) through the 设置 card's own code, the owner only (app/access.py ``is_owner``); ``done`` says the
  card's receipt (已保存：之后新开的话题照这个来。), a row the page may not change (私聊顶层的消息, 免@, ...) is ``failed``.
- ``launch``: a new topic with the page's choices, started at once (app/web_launch.py): its topic card at the top level of the
  private chat, its first turn the owner's words; a worktree's gets the launch card prefilled.
- ``switch``: the topic's configuration changed as 🔁 换配置's 确认更换 changes it (app/web_switch.py, data contract v21); its thread in Feishu
  says so too. Refused while a task of it is queued or runs, for nothing changed, and for a worktree that would have to be made now.
- ``say`` with ``files`` (data contract v21): the owner's attachments, uploaded to the page, are taken from it (app/web_files.py, ``fetch``:
  the page's client) into the topic's incoming_media and listed after the words as a Feishu message's are; one that cannot be taken fails the say.
- ``dismiss``: 不管了, the topic taken off the board as the 看板 card's 不管了 does (app/pins.py dismiss); without the board ``failed``.
- ``tidy_decide``: 好 (``choice`` ok) or 不用 (decline) on the 整理专项 panel's suggestion ``proposal`` (data contract v16), through its
  card's own click (app/project_tidy.py web_decide); done says what came of it, failed why nothing was done (decided already, ...).
- ``tidy``: 整理专项 (app/project_tidy.py start, COVEY_PROJECT_TIDY on): ``scope`` "" for everything, a project id or a word; ``done`` says
  已开始整理，结果发到私聊 (the 整理专项 card goes to the private chat), or 正在整理（12/40） while one runs; off, or too few topics, is ``failed``.
- ``say`` with ``to``, ``integrator`` or ``quote`` (data contract v31, COVEY_COLLAB=1, docs/web.md 协作与三层记忆): without ``to`` of two or
  more and without ``quote.collab`` the words go as above, to the row's topic. With them core/collab.py ``route`` says who owns the
  delivery: the butler or the one picked as before; the butler once, told whom he must find the owner among (the lead alone); a
  collaboration started through ``Collaboration.start`` (``env.collab``: the integrator asks each helper, the owner's words are its
  root ``web-<op_id>``); a quote of a collaboration asks each one picked again (``clarify``), or, none picked, goes to its integrator's
  topic. Off, or without the part, they are ``failed`` (协作没开); the single-target say is the same either way.
- ``stop`` with ``collab``: only that collaboration is stopped (``Collaboration.stop``), the integrator's own task and every helper's work
  stay; off it is ``failed``, never a plain stop of the integrator's task.
- ``memory_fix``: ``entry_id`` of a project's memory corrected as the owner (core/project_memory.py ``fix`` through app/project_context.py
  ``fix_memory``): ``what`` ``scope`` (``applies``), ``once`` or ``confirm``; a topic's own memory is not corrected from the page yet.
- ``recover`` (data contract v33): a button of a turn that did not succeed, ``job_id`` its task, done as the task card's button does it
  (``recover``): 检查并继续 redelivers a saved result or question when the record says so, never running the model again for it.
- ``login`` (self-hosted page, docs/web.md 网页登录确认): a browser asks to sign in, payload ``{request_id, code, browser, os, at}``; the 网页登录确认
  card goes to the private chat (app/web_login.py) and the owner's 允许 / 不是我 is told to the page as a ``login`` item; ``done`` says the card was sent
  (not that the owner agreed), a request over 5 minutes old or without the part is ``failed``.
- ``project_stop``, ``project_finish`` (data contract v34): 停止 as the 专项卡's 停止专项 (or the pause card's 停) does it, the tasks of the
  lead and the member topics asked to stop; 收尾 as the pause card's 收尾, or the owner's choice the lead finishes from, the lead's own gates
  (a member topic running or waiting, the 目标检查表) checked first and their reason said, nothing done.
- ``memory_undo`` (data contract v34): 不对 on a turn's "记下了" line as on its answer card (app/memory_collect.py take_back); a line taken
  back already says so, ``done``.
- ``revisit_cancel`` (data contract v35): 取消 on a topic's 定时回看, ``payload.set_at`` the time it was asked for (core/revisits.py cancel);
  gone already says so, ``done``; one Covey is looking at now, or a newer one that replaced it, is ``failed`` and stays.
- ``revisit_now``: 立即看 on a topic's 定时回看, ``payload.set_at`` the time it was asked for (app/revisits.py trigger_now);
  pulls a matching PENDING record's ``due_at`` forward and wakes the revisits thread; already running is idempotent ``done``.
- ``project_join`` (data contract v38): the owner takes an ordinary topic (``topic_key``) into the project ``project_key``, dragged onto it
  on the page or 移到专项… on a phone, as app/project_members.py join_topic does it with ``by`` owner: its running turn goes on, a question it
  waits on stays his, the lead gets the receipt 主人把话题「…」归进了这个专项 and the topic's cards say 已归进 · 移出. One the owner took out of
  a project before (整理专项 keeps it out for good) he may take in himself. A lead's topic, one of another project, a project that is over
  and the butler's are ``failed`` with the reason, nothing done; one already in that project is ``done``.
The topic or project has to be the owner's private chat's, known and not over; anything else is ``failed`` with the reason.

Rules (AGENTS.md): nothing is sent from under a record's lock; a write to a task is not replayed (the ledger, core/web_sync.py, keeps an
operation from running twice); a task process is not touched except through the click it already takes."""
from __future__ import annotations

import dataclasses
import json
import re
import time
from pathlib import Path

from covey.app import auto_retry, memory_collect, project_clicks, project_lead, project_loop, project_tools, revisits as revisit_rules, stuck_check, web_files, web_local_ops, web_semantic_search
from covey.app.answers import ATTACHMENTS, AnswerIncomplete, actual_submitter, answer_fields, skip_all_fields, submitted_answer
from covey.app.binding import stale_job_card
from covey.app.runtime import job_stage, supplement_target_of
from covey.app.web_settings import WebSettings
from covey.app import steward, web_quota
from covey.app.web_turns import STOP_AUTO_RETRY
from covey.app.topics import topic_target
from covey.core import (board_read, butler_settings, butler_tracks, collab, collab_records, failure, look, project_memory, projects, queued_inputs,
                        revisits, topic_pins, triage, turn_source, turn_words, web_archive as core_web_archive, web_sync)
from covey.core.metrics import timings_of
from covey.core.attachments import ListedAttachment, message_words, parse_attachment_block
from covey.core.butler import is_butler_root, is_butler_root_or_track, is_butler_topic
from covey.core.deliveries import delivery_path
from covey.core.history_storage import append_history
from covey.core.jobs import JOB_STOP_ACTION_KIND, find_job_record, stamp_source_op, topic_job_records, upsert_job_record
from covey.core.locks import resource_lock, topic_lock
from covey.core.state import read_object
from covey.core.statuses import RUNNING
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import load_topic, remember_topic_message, topic_file
from covey.cards.question_cards import SET_ASIDE, SUPPLEMENT
from covey.feishu.events import REPLY_CONTEXT

DONE, FAILED = "done", "failed"
SAY_CHARS = 20000
WEB_STOP_NOTE = "你在网页上停了这个话题"
PREFIX = web_sync.PREFIX  # The message id of the owner's words from the page: ``web-<op_id>``.
TOPIC_ID = re.compile(r"[0-9a-f]{16,128}")
TOKEN = re.compile(r"[0-9A-Za-z_-]{6,128}")
# ``recover``'s actions (data contract v33): core/failure.py's continue, retry, diagnose and split, and 停止自动重试.
RECOVER_ACTIONS = (failure.CONTINUE, failure.RETRY, failure.DIAGNOSE, failure.SPLIT, STOP_AUTO_RETRY)
# The message id of the turn a ``recover`` starts: ``recover-<op_id>``, as a card click's is its event id. Not ``web-``: those are the
# owner's own words (app/project_lead.py OWNER_PREFIXES, app/butler_asks.py, app/collab_flow.py), and a retry or a 看原因 says none.
RECOVER_PREFIX = "recover-"
WEB_JOIN_WHY = "在网页上收进来"  # Why on the 归入记录 and after the lead's receipt (主人把话题「…」归进了这个专项：在网页上收进来).
# 收尾 from the page on a project that is on (no pause put to the owner): the lead's ``owner_choice`` receipt, as the pause card's.
WEB_FINISH = ("主人在网页上选了收尾：这个专项不再开新的话题。请总结做完了什么、还有什么没做完，用 project_note 标 report 告诉主人，"
              "然后调 project_finish（还有话题在做时它会拒绝，等它们结束再收尾）。")
RECOVER_DONE = {failure.DIAGNOSE: "已开一轮只读排查：看看这一轮为什么没成功，不改文件、不重跑",
                failure.SPLIT: "已开始拆小再试：把这件事拆成更小的几步重新做"}


def _bound_turn(jobs, stage, job_id) -> tuple:
    """(the turn #``job_id`` of a topic's ``jobs`` that the page bound the owner's words to, '') while it takes them, else (None,
    why not: ``ended`` or ``paused``). ``stage``: Steering's steer_stage."""
    job = next((each for each in jobs if int(each.job_id) == job_id), None)
    now = stage(job) if job is not None and not getattr(job, "cancelled_before_start", False) else "ended"
    return (None, now) if now in ("ended", "paused") else (job, "")


class Ops:
    """The page's operations done in this Bridge. ``env``: app/butler_env.py ButlerEnv (runtime, topics, state_dir). ``hear(event)``: takes
    the owner's top-level message ``event`` as the Feishu consumer would give it and answers why it did not take it ('' when it did);
    None: the butler cannot be spoken to from the page."""

    def __init__(self, env, hear=None, fetch=None, login=None, on_touch=None, web_terminal=None) -> None:
        self.env = env
        self.web_login = login  # app/web_login.py WebLogin: the 网页登录确认 card of ``login``; None: ``login`` is refused.
        self.web_terminal = web_terminal  # app/web_terminal.py WebTerminal (COVEY_TERMINAL_LISTEN, default off).
        self.hear = hear
        self.fetch = fetch  # request(method, path) of the page's /openapi (app/web_push_client.py Client.request): a say's files; None: none taken.
        self.on_touch = on_touch  # Optional callback(topic_key) to wake WebSync immediately on background updates.
        self.web_settings = WebSettings(env, web_terminal=web_terminal)  # The 设置 page's snapshot (app/web_sync.py) and its changes (``settings``).
        self._stop_forwarded: dict[int, float] = {}  # job_id -> monotonic ts of last forwarded stop (prevents duplicate spam)
        # Idempotency cache for answer attachments: (op_id, topic, file_ids) -> (block, paths), bounded to 128 entries.
        self._answer_attachments: dict[tuple, tuple[str, list[str]]] = {}

    @property
    def runtime(self):
        return self.env.runtime

    def run(self, row) -> tuple:
        """(state, message) of one outbox row; never raises."""
        kind = str(row.get("kind") or "")
        try:
            handler = {"say": self.say, "answer": self.answer, "stop": self.stop, "reopen": self.reopen, "seen": self.seen,
                       "forget": self.forget, "tidy": self.tidy, "settings": self.settings,
                       "dismiss": self.dismiss, "tidy_decide": self.tidy_decide, "launch": self.launch,
                       "switch": self.switch, "memory_fix": self.memory_fix, "recover": self.recover,
                       "login": self.login, "project_finish": self.project_finish, "project_stop": self.project_stop,
                       "memory_undo": self.memory_undo, "revisit_cancel": self.revisit_cancel, "revisit_now": self.revisit_now,
                       "file_preview": self.file_preview, "file_open": self.file_open,
                       "semantic_search": self.semantic_search,
                       "edit_resend": self.edit_resend, "end": self.end,
                       "council": self.council, "council_say": self.council_say, "council_decide": self.council_decide, "council_stop": self.council_stop,
                       "queue_edit": self.queue_edit, "queue_remove": self.queue_remove, "queue_steer": self.queue_steer,
                       "quota_refresh": self.quota_refresh, "quota_config": self.quota_config, "project_join": self.project_join,
                       "project_move": self.project_move, "project_expire": self.project_expire,
                       "project_pin": self.project_pin, "project_lane": self.project_lane, "topic_pin": self.topic_pin, "topic_archive": self.topic_archive,
                       "steward_append": self.steward_append,
                       "stuck_look": self.stuck_look,
                       "stop_and_retry": self.stop_and_retry,
                       "stop_and_switch": self.stop_and_switch,
                       "terminal_ticket": self.terminal_ticket}.get(kind)
            if handler is None:
                raise ValueError(f"不认识的操作：{kind[:20]}")
            chat = self.runtime.access.owner_chat()
            if not chat:
                raise ValueError("Covey 还不知道你的私聊，先在飞书里和机器人说句话")
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            return DONE, handler(Path(self.env.state_dir), chat, row, payload) or "已执行"
        except ValueError as exc:
            return FAILED, str(exc)
        except Exception as exc:  # noqa: BLE001 - the page is told, the Bridge goes on
            self.runtime.log(f"web op {kind} failed: {type(exc).__name__}")
            return FAILED, f"执行出错：{type(exc).__name__}"

    def quota_refresh(self, state, chat, row, payload):
        return web_quota.refresh(self.fetch, payload.get("skip", []))

    def quota_config(self, state, chat, row, payload):
        if not self.runtime.access.is_owner(self.runtime.owner_open_id):
            raise ValueError("只有机器人主人能改资源额度配置")
        return web_quota.configure(self.fetch, payload)

    def terminal_ticket(self, state, chat, row, payload):
        """Mint one short-lived single-use in-memory ticket for direct Web Terminal handshake (owner only)."""
        if not self.runtime.access.is_owner(self.runtime.owner_open_id):
            raise ValueError("只有机器人主人可以使用内嵌终端")
        if self.web_terminal is None or not self.web_terminal.enabled():
            raise ValueError("当前节点未开启内嵌终端")
        cwd = str(payload.get("cwd") or "").strip()
        if not cwd and row.get("topic_key"):
            try:
                tdata = load_topic(state, str(row.get("topic_key") or ""))
                if tdata and tdata.get("chat_id") == chat:
                    ws_name = str(tdata.get("workspace") or "").strip()
                    if ws_name:
                        from covey.core import workspaces as ws_core
                        from covey.core.state import read_json
                        cfg_path = ws_core.config_path(state)
                        raw_ws = read_json(cfg_path).get("workspaces", {}) if cfg_path.is_file() else {}
                        val = raw_ws.get(ws_name) if isinstance(raw_ws, dict) else None
                        if isinstance(val, str) and ":" not in val.split("/", 1)[0]:
                            cwd = val
            except Exception:
                pass
        attach_id = str(payload.get("attach_id") or "").strip()
        ctx = self.web_settings.context()
        result = self.web_terminal.issue_ticket(ctx, self.runtime.owner_open_id, cwd=cwd, attach_id=attach_id)
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _butler_family(topic: str, chat: str) -> tuple:
        """All topic ids of the butler family when ``topic`` is the butler root, else ``(topic,)`` alone."""
        return butler_tracks.family_ids(chat) if is_butler_root(topic, chat) else (topic,)

    @staticmethod
    def _target_job_id(payload: dict) -> int | None:
        raw = payload.get("target_job_id")
        if raw is None or isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            return raw if raw > 0 else None
        text = str(raw).strip()
        return int(text) if text.isdigit() and int(text) > 0 else None

    def butler_line(self, state, chat, key, row=None):
        """(app, ctx) of the butler's root topic or one of its parallel tracks (slot 0..SLOTS)."""
        try:
            data = load_topic(state, key)
        except (OSError, ValueError):
            data = {}
        if not data or data.get("chat_id") != chat or data.get("retired"):
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        app = (getattr(self.env.topics, "apps", None) or {}).get(data.get("harness_id"))
        if app is None:
            raise ValueError("管家的 Harness 现在不可用")
        if hasattr(app.submission, "rootless_context"):
            ctx = topic_target(app, chat, {**data, "topic_id": key})
            return app, (dataclasses.replace(ctx, topic_id=key) if dataclasses.is_dataclass(ctx) else ctx)
        message = PREFIX + str((row or {}).get("op_id") or "")
        remember_topic_message(state, key, chat, message)
        ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        return app, (dataclasses.replace(ctx, topic_id=key) if dataclasses.is_dataclass(ctx) else ctx)

    def topic(self, state, chat, key, *, allow_butler: bool = False):
        """(app, ctx) of the owner's topic ``key``; ValueError when it is not one (unknown, another chat's, retired, the butler's).
        With ``allow_butler``, the butler's root topic is accepted (never a raw parallel track id).
        A project's lead is one too (``lead_topic``), so its question is answered, set aside and stopped from the page as on its card."""
        key = str(key or "")
        if allow_butler and is_butler_root(key, chat):
            return self.butler_line(state, chat, key)
        found = self.env.topics.target(state, key, chat)
        if found is None:
            return self.lead_topic(state, chat, key)
        app, ctx, _ = found
        return app, dataclasses.replace(ctx, topic_id=key)

    def lead_topic(self, state, chat, key):
        """(app, ctx) of the project's lead ``key`` in ``chat``: ``Topics.target`` gives none for a lead (its Traits row is no card
        target), so the context is the one the page's say to it takes (app/butler_projects.py lead_target), the lead's topic as a
        click on its question card in Feishu reaches it. ValueError for any other topic, a lead of another chat, or projects off."""
        from covey.app.butler_projects import lead_target
        record = projects.lead_record(state, key, chat) if key else {}
        found = lead_target(self.env, record) if record and record.get("chat_id") == chat else None
        if found is None or found[1].topic_id != key:
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        return found

    def question_target(self, state, chat, key, row):
        """(app, ctx) for answering, dismissing or stopping a question on an ordinary topic, a project lead or the butler
        (root or parallel track)."""
        topic = str(key or "")
        if is_butler_root_or_track(topic, chat):
            return self.butler_line(state, chat, topic, row)
        lead = projects.lead_record(state, topic, chat)
        if lead:
            from covey.app.butler_projects import lead_target
            found = lead_target(self.env, lead)
            if found is None:
                raise ValueError("这个专项的负责人话题读不到")
            return found
        return self.topic(state, chat, topic)

    # -- say ---------------------------------------------------------------------------------------------------------------

    def say(self, state, chat, row, payload) -> str:
        topic, text = str(row.get("topic_key") or ""), str(payload.get("text") or "").strip()
        files = web_files.listed(payload.get("files"))
        if len(text) > SAY_CHARS:
            raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
        picked = self.picked(payload)
        quote = payload.get("quote") if isinstance(payload.get("quote"), dict) else {}
        integrator = payload.get("integrator")
        if steward.ENTRY in picked:
            if not self.runtime.access.is_owner(self.runtime.owner_open_id):
                raise ValueError("只有主人能交办幕僚长")
            if (payload.get("room") is not True or not is_butler_root(topic, chat) or files or picked != payload["to"]
                    or any(payload.get(field) for field in ("models", "integrator", "quote", "collab"))):
                raise ValueError("请在大厅单独交办幕僚长，不带引用、附件或协作汇总方")
            targets = [key for key in picked if key != steward.ENTRY]
            command, steward_note = steward.parse_room_instruction(state, chat, targets, text)
            return self.tell_butler(chat, row, command, steward_note=steward_note)
        if not text and not files:
            raise ValueError("话是空的")
        self_quote = (quote.get("topic_key") == topic and topic != steward.ENTRY and payload.get("room") is not True
                      and not picked and not integrator and not quote.get("collab") and not payload.get("models"))
        if (integrator or quote) and not self_quote:
            for key in [topic, *picked, integrator, quote.get("topic_key")]:
                if key and (key == steward.ENTRY or "coordinating" in projects.lead_record(state, key, chat)):
                    raise ValueError("幕僚长只接受单独点名，不参与话题协作")
        raw_models = payload.get("models")
        if isinstance(raw_models, list) and raw_models and not is_butler_root(topic, chat) and payload.get("room") is not True:
            return self.say_model_subagents(state, chat, row, payload, text, files)
        if self.collaborating(topic, payload):
            return self.say_collab(state, chat, row, payload)
        topic = self.aimed(topic, payload)
        if is_butler_root(topic, chat):
            return self.tell_butler(chat, row, self.attach(state, topic, text, files))
        lead = projects.lead_record(state, topic, chat)
        if "coordinating" in lead:
            if not self.runtime.access.is_owner(self.runtime.owner_open_id):
                raise ValueError("只有主人能联系幕僚长")
            if not lead["coordinating"] or lead.get("expired") or lead["state"] != projects.ACTIVE:
                raise ValueError("这位幕僚长已不在跟进，请刷新后重新点名")
        app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
        steering = app.steering
        want_queue = payload.get("queue") is True
        target_job_id = self._target_job_id(payload)
        op_id = str(row.get("op_id") or "").strip()
        target_live, stale = None, ""
        if not want_queue and target_job_id is not None:
            target_live, stale = _bound_turn(self.runtime.jobs.topic_jobs(topic, chat), steering.steer_stage, target_job_id)
        raw_text = text
        attachments_block = self.attach(state, topic, "", files)
        text = "\n\n".join(part for part in (raw_text, attachments_block) if part)
        # A topic's words while its question waits answer it (``answer_with_words``). A lead's are a turn of its own and its question
        # waits on, as the owner's Feishu message to it that does not quote the question's card is (app/interaction.py: the butler's
        # family answers at the top level); they were refused, while the page's box said to write there (T952).
        if not lead and not stale and self.asking(state, chat, topic):
            return self.answer_with_words(state, chat, topic, row, text)
        if attachments_block and lead:
            lead = projects.read_record(state, lead["id"]) or lead  # Its turn may have finished the project while they came.
        message = PREFIX + str(row.get("op_id"))
        owner = self.runtime.owner_open_id or ""
        remember_topic_message(state, topic, chat, message)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if where.topic_id != topic:
            raise ValueError("这个话题现在不能收话")

        def owner_came_in():
            """His words went to the topic, or may have: only now is a finished project open again (a steer reaches no
            owner_turn) and the lead told what he said. A say that failed leaves a finished project finished. An error is
            only logged: a say told to have failed is sent again."""
            try:
                if lead and lead.get("state") == projects.DONE:
                    projects.update(state, lead["id"], project_loop.owner_spoke)
                project_loop.heard(state, topic, text)  # The owner's word in a project's thread: a receipt, as a Feishu message makes.
            except (KeyError, ValueError, OSError) as exc:
                self.runtime.log(f"web say sent, its project not told op={op_id}: {type(exc).__name__}")

        topic_jobs = self.runtime.jobs.topic_jobs(topic, chat)
        if attachments_block and target_live is not None:
            # Taking attachments took seconds: check the bound turn again so we never merge into a newer turn.
            target_live, stale = _bound_turn(topic_jobs, steering.steer_stage, target_job_id)
        has_active = any(steering.steer_stage(j) != "ended" for j in topic_jobs)
        if want_queue and has_active:
            queued_inputs.enqueue_item(state, topic, f"q-{row.get('op_id')}", text)
            owner_came_in()
            if self.on_touch is not None:
                self.on_touch(topic)
            return "已加入待发队列，当前轮结束后自动执行（执行前随时可改可删）"
        if not has_active and payload.get("now") is not True and self.subagents_hold(topic):
            # The main model runs no turn but its @-model subagents do (data contract v37 subagents_only): what the owner
            # says goes after their handover, not into a turn beside them. ``now`` (立即发送, queue_steer) starts one.
            queued_inputs.enqueue_item(state, topic, f"q-{row.get('op_id')}", text)
            owner_came_in()
            if self.on_touch is not None:
                self.on_touch(topic)
            return "子 Agent 还在做，已加入待发队列，等它交回、主模型看完后自动发（执行前随时可改可删）"
        # The task that runs, not a message queued behind it (app/runtime.py supplement_target).
        live = None if (want_queue or stale) else (
            target_live if target_live is not None else supplement_target_of(topic_jobs, steering.steer_stage)
        )
        if live is not None and steering.steer_stage(live) != "paused":
            # Only a turn he saw on the page is his choice; a lead's wake-up is the Bridge's, any turn of its topic will do.
            only_this_turn = target_live is not None and not (lead and projects.wake_turn(target_live))
            try:
                requeue = {
                    "text": text,
                    "prompt": text,
                    "topic": True,
                    **({"sender_id": owner} if owner else {}),
                    **({"address": projects.LEAD_ALIAS_PREFIX + str(lead["id"])} if lead else {}),
                    **({"bound": True} if only_this_turn else {}),
                }
                saved = steering.deliver_steer(where, live, text, message, asked=message_words(text), requeue=requeue)
                owner_came_in()
                stamp_source_op(state, str(getattr(live, "message_id", "") or ""), op_id, supplement=True)
                return (f"已并进排队中的任务 #{live.job_id}，它开始时一起处理" if (saved or {}).get("merged")
                        else f"已作为补充交给在做的任务 #{live.job_id}")
            except SteerUncertain:
                owner_came_in()
                if callable(getattr(steering, "watch_steer", None)):
                    steering.watch_steer(where, delivery_path(state, topic, message))
                return ("补充可能已经送到，没有重发；请到任务里看一眼" if only_this_turn else
                        "补充可能已经送到，没有重发；确认没送到时会自动另排一轮")
            except SteerRefused as exc:
                self.runtime.log(f"web say queued instead job=#{live.job_id}: {exc}")
                if target_live is not None:
                    race_stage = steering.steer_stage(target_live)
                    if race_stage in ("ended", "paused"):
                        stale = race_stage
                if lead:
                    lead = projects.read_record(state, lead["id"]) or lead  # That turn may have finished the project as it ended.
        append_history(where.history_path, "user", text, {
            "message_id": message, "chat_id": chat,
            **({"sender_id": owner} if owner else {}),
            **({"source_op": op_id} if op_id else {}),
        })
        from covey.app.submission import HarnessChanged
        from covey.app.topics import RetiredHarness
        try:
            queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner)
        except HarnessChanged:
            try:
                lead = projects.lead_record(state, topic, chat)
                app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
                where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
                if where.topic_id != topic:
                    raise ValueError("这个话题现在不能收话") from None
                queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner)
            except (HarnessChanged, RetiredHarness):
                raise ValueError("话题配置已变化，本轮未入队，请重试") from None
        if queued is None:
            raise ValueError("话题现在排不上这一轮，话已记进历史但没有开始")
        owner_came_in()
        stamp_source_op(state, message, op_id)
        if stale == "paused":
            return "上一轮已暂停等待回答，消息已排到待执行队列，将在回答问题后继续执行"
        if stale:
            return "上一轮已结束，已为你开启新一轮"
        return "已开下一轮"

    # -- say to several, or to a collaboration ------------------------------------------------------------------------------

    @staticmethod
    def picked(payload) -> list:
        """The participants the say named (``to``), in the order picked, each once; [] for none or a field that is no list."""
        raw = payload.get("to")
        return list(dict.fromkeys(str(key) for key in raw if isinstance(key, str) and key)) if isinstance(raw, list) else []

    @staticmethod
    def quoted_collab(payload) -> str:
        quote = payload.get("quote")
        return str(quote.get("collab") or "") if isinstance(quote, dict) else ""

    def aimed(self, topic, payload) -> str:
        """The topic a say that is no collaboration goes to: ``topic``, the page's topic_key, save in the room with one picked alone (no
        integrator, no quote): the page's ``route`` sends that to the one picked (the butler's desk when it is the butler), so a topic_key
        that is someone else is the page's slip, and the one the owner picked is whom he spoke to (T1122: words to a lead went to the butler)."""
        picked = self.picked(payload)
        if (payload.get("room") is not True or len(picked) != 1 or picked[0] == topic or payload.get("integrator")
                or isinstance(payload.get("quote"), dict)):
            return topic
        self.runtime.log(f"web say goes to the one picked, not topic_key={topic[:12]}: to={picked[0][:12]}")
        return picked[0]

    def collaborating(self, topic, payload) -> bool:
        """Whether the say goes through ``route`` (several picked, one that is not the page's topic, or a quote of a collaboration). A say
        to one, the topic it is sent to, is as it was before the page knew of collaborations."""
        picked = self.picked(payload)
        if self.quoted_collab(payload) or len(picked) > 1:
            return True  # Off, or without the part, ``say_collab`` says so: nothing goes to one of them instead.
        return len(picked) == 1 and payload.get("room") is not True and picked[0] != topic and turn_source.enabled() and self.collab is not None

    @property
    def collab(self):
        """The Bridge's ``collab`` part (app/collab_flow.py Collaboration; ButlerEnv.collab), None without one."""
        return getattr(self.env, "collab", None)

    def collab_ready(self):
        """The part, when COVEY_COLLAB is on and the Bridge has it; ValueError (said to the page) otherwise."""
        from covey.app import collab_checks
        if not turn_source.enabled():
            raise ValueError(collab_checks.OFF)
        if self.collab is None:
            raise ValueError("这个 Bridge 没有协作部件")
        return self.collab

    def collab_ctx(self, state, chat, topic=""):
        """The context ``Collaboration`` is called with: the integrator's own when it is a topic, else the default app's."""
        found = self.env.topics.target(state, topic, chat) if topic else None
        if found is not None:
            return found[1]
        from covey.app.web_launch import base_app
        return base_app(self.env)[1]

    def say_collab(self, state, chat, row, payload) -> str:
        """The page's say with several picked or a quote of a collaboration: ``route`` (core/collab.py) decides, as it does in Feishu."""
        from covey.app import collab_checks as checks
        topic, text = str(row.get("topic_key") or ""), str(payload.get("text") or "").strip()
        room = payload.get("room") is True
        picked, quoted = self.picked(payload), self.quoted_collab(payload)
        gateway = self.collab_ready()

        def who(key, optional=False):
            found = checks.participant(state, chat, key)
            if found is None and not optional:
                raise ValueError(f"{str(key)[:12]} 不能参与协作（不在你的私聊里，或是代答话题）")
            if found and found.project and "coordinating" in projects.read_record(state, found.project):
                raise ValueError("幕僚长只协调点名专项，不参与话题协作")
            return found
        mentions = tuple(who(key) for key in picked)
        here = None if room else who(topic)
        quote = None
        raw = payload.get("quote") if isinstance(payload.get("quote"), dict) else {}
        if quoted:
            record = collab_records.read(state, quoted)
            if not record or record.get("chat_id") != chat:
                raise ValueError("找不到被引用的这次协作")
            lead = who(str((record.get("integrator") or {}).get("key") or ""))
            quote = collab.Quote(of=(who(str(raw.get("topic_key"))) if raw.get("topic_key") else lead), collab=quoted, integrator=lead)
        elif raw.get("topic_key"):
            quoted_by = who(str(raw.get("topic_key")), optional=True)
            quote = collab.Quote(of=quoted_by) if quoted_by is not None else None
        integrator = who(str(payload.get("integrator"))) if payload.get("integrator") else None
        route = collab.route(collab.Entry(where=collab.ROOM if room else collab.IN_TOPIC, here=here, mentions=mentions, quote=quote,
                                          integrator=integrator))

        def label(key):
            return checks.label(state, chat, who(key))
        plain = {key: value for key, value in payload.items() if key not in ("to", "integrator", "quote")}
        if route.to == collab.REFUSED:
            raise ValueError(route.reason)
        if route.to == collab.DESK:
            from covey.core.butler import butler_topic_id
            return self.say(state, chat, {**row, "topic_key": butler_topic_id(chat)}, plain)
        if route.to == collab.DIRECT:
            return self.say(state, chat, {**row, "topic_key": route.owner}, plain)
        if route.to == collab.ROUTER:
            from covey.core.butler import butler_topic_id
            names = "、".join(label(key) for key in route.helpers)
            note = f"（主人在网页上点了 {names}，想请他们办这件事：先找出这件事归谁，再按他的意思办。）\n"
            return self.tell_butler(chat, row, self.attach(state, butler_topic_id(chat), note + text, web_files.listed(payload.get("files"))))
        ctx = self.collab_ctx(state, chat, route.owner)
        if route.collab:
            if not picked:  # His words to the collaboration, no one picked: its integrator takes them as it takes his words.
                return self.say(state, chat, {**row, "topic_key": route.owner}, plain)
            said, refused = [], []
            for key in picked:
                done = gateway.clarify(ctx, route.collab, key, text)
                if done.get("refused"):
                    refused.append(f"{label(key)}：{done['refused']}")
                else:
                    said.append(label(key))
            if not said:
                raise ValueError("没有问出去：" + "；".join(refused))
            return "已再问 " + "、".join(said) + ("；没问成：" + "；".join(refused) if refused else "")
        made = gateway.start(ctx, chat, root={"message_id": PREFIX + str(row.get("op_id")), "words": text},
                             integrator=route.owner, asks=[{"to": key, "question": text} for key in route.helpers],
                             owner_named=list(picked), asserted_by=turn_source.PARTY_OWNER)
        if made.get("refused"):
            raise ValueError(str(made["refused"]))
        asks = "、".join(label(key) for key in route.helpers)
        return (f"这次协作之前已经发起过：{label(route.owner)} 汇总，问 {asks}" if made.get("again")
                else f"已发起协作：{label(route.owner)} 汇总，问 {asks}")

    def attach(self, state, topic, text, files) -> str:
        """``text`` with ``files`` taken from the page into the topic's incoming_media and listed after it; ``text`` itself without files."""
        if not files:
            return text
        if self.fetch is None:
            raise ValueError("Covey 现在取不到网页上的附件")
        return web_files.with_files(text, web_files.fetch(self.fetch, state / "topics" / topic / "incoming_media", files))

    def switch(self, state, chat, row, payload) -> str:
        from covey.app import binding, web_switch
        if not self.runtime.access.is_owner(self.runtime.owner_open_id or ""):
            raise ValueError("只有主人能换配置")
        topic = str(row.get("topic_key") or "")
        if is_butler_root(topic, chat):
            msg = web_switch.switch_butler(self.env, row.get("op_id"), chat, payload)
            if self.on_touch is not None:
                self.on_touch(topic)
            return msg
        if is_butler_root_or_track(topic, chat):
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        mode = str(payload.get("mode") or "").strip()
        if not mode and payload.get("force") is True:
            mode = "stop_and_switch"
        if mode:
            if mode not in binding.LEAD_SWITCH_MODES:
                raise ValueError(f"不认识的切换方式：{mode}")
            if mode == "next_turn":
                msg = web_switch.lead_switch_next_turn(self.env, row.get("op_id"), chat, topic, payload)
            else:
                msg = web_switch.lead_stop_and_switch(
                    self.env, row.get("op_id"), chat, topic, payload,
                    stop_fn=lambda: self.stop(state, chat, row, {}),
                )
            if self.on_touch is not None:
                self.on_touch(topic)
            return msg
        msg = web_switch.switch(self.env, row.get("op_id"), chat, topic, payload)
        # Clear any stale pending_switch on a lead after a normal idle switch succeeds.
        lead = projects.lead_record(state, topic, chat)
        if lead:
            from covey.app import lead_harness
            found = lead_harness.target(self.env.topics, state, topic, chat, allow_alias=True)
            if found is not None:
                binding.clear_pending_lead_switch(found[1])
        if self.on_touch is not None:
            self.on_touch(topic)
        return msg

    def lead_app(self, state, record):
        """The Harness app of the project's lead, whose topic is the page's say target as the project card's quoted reply is in Feishu
        (app/butler_projects.py lead_target); ValueError for a project that was cancelled or whose lead cannot be spoken to (a finished
        one takes the owner's words and opens again, ``say``)."""
        from covey.app.butler_projects import lead_target
        if record.get("state") == projects.CANCELLED:
            raise ValueError("这个专项已经取消，负责人不再收话")
        found = lead_target(self.env, record)
        if found is None:
            raise ValueError("这个专项的负责人话题读不到，话没有发出")
        return found[0]

    def tell_butler(self, chat, row, text, *, steward_note="") -> str:
        """``text`` as the owner's message at the top level of the private chat (``hear``); the butler's route is the one a Feishu
        message takes. ValueError (said to the page) when the butler is off or cannot take it."""
        owner = self.runtime.owner_open_id or ""
        if self.hear is None or not owner:
            raise ValueError("管家现在收不了网页上的话")
        message = PREFIX + str(row.get("op_id"))
        event = {"message_id": message, "chat_id": chat, "chat_type": "p2p", "sender_id": owner, "sender_type": "user",
                 "message_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False),
                 REPLY_CONTEXT: True, "create_time": str(int(time.time() * 1000))}
        if steward_note:
            event["steward_note"] = steward_note
        why = self.hear(event)
        if why:
            raise ValueError(why)
        op_id = str(row.get("op_id") or "").strip()
        if self.env.state_dir and op_id:
            stamp_source_op(Path(self.env.state_dir), message, op_id)
        return "已交给管家"

    def answer_with_words(self, state, chat, topic, row, text) -> str:
        """The owner's words to a topic waiting on a question, as a message in its thread in Feishu: the answer of the one question waiting
        (written, as the card's answer box takes it); several, or one the lead holds, are refused and stay open."""
        from covey.core.store import directory_store
        waiting = sorted((record for _, record in directory_store(state / "questions").query(chat_id=chat, topic_id=topic, status="pending")
                          if record.get("status", "pending") == "pending" and not record.get("display_pending")),
                         key=lambda record: record.get("created_at") or 0)
        held = next((record for record in waiting if triage.held(record)), None)
        if held is not None:
            if isinstance(held.get("steward"), dict):
                who = butler_settings.load(state).steward_profile.title
                raise ValueError(f"这个问题还在{who}审阅中，到时间会转给你")
            raise ValueError("这个问题还在专项负责人手上，到时间会转给你")
        if len(waiting) != 1 or len(waiting[0].get("questions") or []) != 1:
            raise ValueError("有几道题在等你，请在题目里逐题回答")
        record = waiting[0]
        app, ctx = self.topic(state, chat, topic)
        app.questions.submit_answer(ctx, chat, str(record.get("token")), {"answer_0": text}, PREFIX + str(row.get("op_id")))
        return "已作为这道题的回答交给任务"

    @staticmethod
    def asking(state, chat, topic) -> bool:
        """Whether a question of ``topic`` is shown to the owner and waits for the answer."""
        from covey.core.store import directory_store
        return any(row.get("status", "pending") == "pending" and not row.get("display_pending")
                   for _, row in directory_store(state / "questions").query(chat_id=chat, topic_id=topic, status="pending"))

    @staticmethod
    def _files_summary(files) -> str:
        """Human-readable summary for answer attachments (starts with 附件： so web_images.scrub avoids duplicating it)."""
        images = [f for f in files if str(f.get("mime") or "").startswith("image/")]
        docs = [f for f in files if not str(f.get("mime") or "").startswith("image/")]
        parts = []
        if images:
            parts.append(f"图片 {len(images)} 张")
        if docs:
            names = [str(f.get("name") or "").strip() for f in docs if str(f.get("name") or "").strip()]
            suffix = f"（{'、'.join(names[:3])}{' 等' if len(names) > 3 else ''}）" if names else ""
            parts.append(f"文件 {len(docs)} 个{suffix}")
        return f"附件：{'、'.join(parts)}" if parts else ""

    def _attach_answer_files(self, state, topic, op_id, files) -> str:
        """Idempotently land ``files`` into ``topics/<topic>/incoming_media`` for an ``answer`` op:
        retrying with the same ``op_id`` (or already-landed immutable upload ids) reuses existing files without
        re-downloading or writing duplicates."""
        if not files:
            return ""
        ids = tuple(str(f["id"]) for f in files)
        cache_key = (str(op_id or ""), str(topic), ids)
        if op_id and cache_key in self._answer_attachments:
            block, paths = self._answer_attachments[cache_key]
            if paths and all(Path(p).is_file() for p in paths):
                return block
        media_dir = Path(state) / "topics" / str(topic) / "incoming_media"
        reused = []
        if op_id and media_dir.is_dir():
            for each in files:
                prefix = f"web-{each['id'][:16]}-"
                matches = sorted(p for p in media_dir.glob(prefix + "*") if p.is_file() and p.stat().st_size > 0)
                if not matches:
                    reused = []
                    break
                mime = str(each.get("mime") or "")
                kind = "image" if mime.startswith("image/") else "file"
                name = "" if kind == "image" else str(each.get("name") or matches[0].name)
                reused.append(ListedAttachment(kind, name, str(matches[0])))
        if reused:
            block = web_files.with_files("", reused)
            paths = [item.path for item in reused]
        else:
            block = self.attach(state, topic, "", files)
            paths = [item.path for item in parse_attachment_block(block)]
        if op_id:
            if len(self._answer_attachments) >= 128:
                self._answer_attachments.pop(next(iter(self._answer_attachments)))
            self._answer_attachments[cache_key] = (block, paths)
        return block

    # -- answer ------------------------------------------------------------------------------------------------------------

    def answer(self, state, chat, row, payload) -> str:
        token, topic = str(payload.get("token") or ""), str(row.get("topic_key") or "")
        op_id = str(row.get("op_id") or "")
        if not TOKEN.fullmatch(token):
            raise ValueError("没有问题编号")
        record = read_object(state / "questions" / (token + ".json"))
        asked = str(record.get("topic_id") or "") if record else ""
        track_row = bool(topic) and is_butler_root_or_track(topic, chat) and not is_butler_root(topic, chat)
        mine = (not track_row) and (
            asked == topic or (is_butler_root(topic, chat) and is_butler_root_or_track(asked, chat))
        )
        if not record or record.get("chat_id") != chat or (topic and not mine):
            raise ValueError("这个问题不认识，或不属于你的私聊")
        if payload.get("restore") is True or payload.get("aside") is True:
            return self.aside(state, chat, row, record, restore=payload.get("restore") is True)
        if record.get("status", "pending") != "pending":
            return self.settled(state, record, payload, op_id=op_id)
        if triage.held(record):
            if isinstance(record.get("steward"), dict):
                who = butler_settings.load(state).steward_profile.title
                raise ValueError(f"这个问题还在{who}审阅中，到时间会转给你")
            raise ValueError("这个问题还在专项负责人手上，到时间会转给你")
        topic = str(record.get("topic_id") or topic)
        app, ctx = self.question_target(state, chat, topic, row)
        note = payload.get("note")
        note = str(note).strip() if isinstance(note, str) else ""
        files = web_files.listed(payload.get("files"))
        attach_summary = self._files_summary(files)
        # ``skip``, and ``ask`` from a page before v29 (先问一句 folded into 提交回答): the 补充说明 and/or attachments alone.
        if payload.get("skip") is True or payload.get("ask") is True:
            if not note and not files:
                raise ValueError("补充说明是空的：写上你想说的或附上文件再提交")
            attachments = self._attach_answer_files(state, topic, op_id, files)
            try:
                fields = skip_all_fields(
                    record.get("questions") or [],
                    {SUPPLEMENT: note, **({ATTACHMENTS: attachments} if attachments else {})},
                )
            except AnswerIncomplete:
                raise ValueError("补充说明是空的：写上你想说的或附上文件再提交") from None
            app.questions.submit_answer(ctx, chat, token, fields, PREFIX + op_id)
            if self.on_touch is not None:
                self.on_touch(topic)
            return "补充说明已交给任务（题目算没答）"
        # Validate answer structure before fetching remote attachment bytes so bad payloads never write incoming_media.
        if files:
            answer_fields(record, payload.get("answers"), note, owner=True, attachments=attach_summary or "附件", attach_summary=attach_summary)
        attachments = self._attach_answer_files(state, topic, op_id, files)
        fields = answer_fields(record, payload.get("answers"), note, owner=True, attachments=attachments, attach_summary=attach_summary)
        app.questions.submit_answer(ctx, chat, token, fields, PREFIX + op_id)
        if self.on_touch is not None:
            self.on_touch(topic)
        if (note or attachments) and not any(key.startswith(("option_", "answer_")) for key in fields):
            return "补充说明已交给任务（题目算没答）"
        return "答案已交给任务"

    def aside(self, state, chat, row, record, *, restore=False) -> str:
        """不处理 (or, ``restore``, its 撤销) on the question ``record`` as its card's button does (app/questions.py set_aside, restore):
        off 等你 with every question 不回答此题, told to the topic's next turn; until then 撤销 opens it again. For the butler, a
        project lead or a live/paused native question (where SET_ASIDE is not offered), ``aside`` cancels the open question and
        ends the turn waiting on it so it leaves 要你处理 cleanly."""
        from covey.cards.question_cards import aside_offered
        token, topic = str(record.get("token") or ""), str(record.get("topic_id") or "")
        if not restore and record.get("status", "pending") not in ("pending", SET_ASIDE):
            return self.settled(state, record, {"skip": True})
        if not restore and triage.held(record):
            if isinstance(record.get("steward"), dict):
                who = butler_settings.load(state).steward_profile.title
                raise ValueError(f"这个问题还在{who}审阅中，到时间会转给你")
            raise ValueError("这个问题还在专项负责人手上，到时间会转给你")
        app, ctx = self.question_target(state, chat, topic, row)
        event = PREFIX + str(row.get("op_id"))
        if restore:
            if is_butler_root_or_track(topic, chat) or projects.lead_record(state, topic, chat):
                raise ValueError("这道题收掉后不能撤销；有话直接再说一句")
            if not app.questions.restore(ctx, chat, token, event):
                return "这组题已经在等你回答了"
            if self.on_touch is not None:
                self.on_touch(topic)
            return "已撤销：题目重新等你回答"
        if is_butler_root_or_track(topic, chat) or projects.lead_record(state, topic, chat) or not aside_offered(record):
            from covey.app import binding
            binding.retire_open_questions(self.env.topics, app, ctx, chat, reason="web_stop", job_status="cancelled", by="web",
                                          message=WEB_STOP_NOTE)
            if self.on_touch is not None:
                self.on_touch(topic)
            return "已收掉这道题：不再算进要你处理"
        if not app.questions.set_aside(ctx, chat, token, event, by=self.runtime.owner_open_id or ""):
            return "这组题已经先不管了"
        if self.on_touch is not None:
            self.on_touch(topic)
        return "先不管了：每题记为不回答，话题下一轮开始时告诉模型；在那之前可以撤销"

    @staticmethod
    def settled(state, record, payload, *, op_id: str = "") -> str:
        """The answer to a question that no longer waits: only a confirmed answer actually submitted by the owner
        itself matches as 'already answered with the same answer' (a second click, or the page showing the form until
        its next push), nothing sent again; any other is refused with who closed the question and how, and what to do
        now (app/web_pairing.py settled_words)."""
        from covey.app import triage as app_triage, web_pairing
        from covey.core.store import directory_store
        topic = str(record.get("topic_id") or "")
        cancelled_delivery = record.get("delivery_cancelled") is True or record.get("delivery_state") == "cancelled"
        if (op_id and not cancelled_delivery and record.get("status") in ("answered", "submitting")
                and record.get("answer_event") == PREFIX + op_id and actual_submitter(record) == "owner"):
            if not app_triage.delivery_confirmed(record):
                return "你的回答已经保存，正在等待原任务确认；这次没有重复发送，稍等看话题里的结果。"
            return "这题你已经答过同样的答案，已经交给任务，这次没有重复发送"
        if (actual_submitter(record) == "owner" and app_triage.delivery_confirmed(record)
                and record.get("status") == "answered"
                and record.get("response_kind") != "feedback" and payload.get("skip") is not True):
            try:
                files = web_files.listed(payload.get("files"))
                attach_summary = Ops._files_summary(files)
                given = submitted_answer(
                    record,
                    answer_fields(
                        record,
                        payload.get("answers"),
                        payload.get("note"),
                        owner=True,
                        attachments=attach_summary,
                        attach_summary=attach_summary,
                    ),
                )[0]
            except (ValueError, KeyError, TypeError):
                given = None
            if given is not None and given == record.get("answers"):
                return "这题你已经答过同样的答案，已经交给任务，这次没有重复发送"
        records = topic_job_records(state, topic) if topic else []
        rows = [row for _, row in directory_store(state / "questions").query(topic_id=topic)] if topic else []
        raise ValueError(web_pairing.settled_words(record, records, rows))

    # -- launch ------------------------------------------------------------------------------------------------------------

    def launch(self, state, chat, row, payload) -> str:
        """A new topic with the choices made on the page (app/web_launch.py launch), the owner's only (app/access.py
        ``is_owner``); ``done`` says 已开 T23「…」：直接开工."""
        from covey.app import web_launch
        if not self.runtime.access.is_owner(self.runtime.owner_open_id or ""):
            raise ValueError("只有机器人主人能开话题")
        if row.get("project_key"):
            payload = {**payload, "project_key": row["project_key"]}
        return web_launch.launch(self.env, row.get("op_id"), chat, payload, fetch=self.fetch)

    def opened_topic(self, row) -> str:
        """The topic a ``launch`` row opened ('' for none): the push builds it on its next step, so the page can open it at once."""
        from covey.app import web_launch
        if row.get("kind") != "launch" or not self.env.state_dir:
            return ""
        return str(read_object(web_launch.record_path(self.env.state_dir, row.get("op_id"))).get("topic_id") or "")

    # -- dismiss -----------------------------------------------------------------------------------------------------------

    def dismiss(self, state, chat, row, payload) -> str:
        """不管了 on the page: the topic taken off the board as 不管了 on the 看板 card does it (app/pins.py ``dismiss``, the
        board's record; no job or question changes), so the 看板, 手上的事 and the next push (``board`` "") all leave it. Without the
        board (app/overview.py ``dismissable``) it is ``failed``: the page keeps it on this device only."""
        from covey.app.overview import dismissable
        from covey.app.pins import dismiss
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        if not dismissable():
            raise ValueError("没开看板（手上的事和 Pin），只记在这台设备上")
        return "已从看板拿掉" if dismiss(state, chat, [topic], time.time(), "waiting") else "已经拿掉了"

    def end(self, state, chat, row, payload) -> str:
        """终结 on the page's 看板: the topic's task at work stopped (as 停止 does), its pending automatic retry cancelled (as
        停止自动重试 does), and the topic recorded as ended (core/web_ended.py), so it leaves 要你处理 and shows 已停止 until its next
        turn. Works with the pinned board off; with it on the topic is taken off the board too (``dismiss``). Never the butler's."""
        from covey.app.overview import dismissable
        from covey.app.pins import dismiss
        from covey.core import web_ended
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat or data.get("retired"):
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        if is_butler_root(topic, chat):
            raise ValueError("管家的对话不能终结")
        from covey.core import model_council as core_council
        done = []
        if self.runtime.jobs.topic_jobs(topic, chat) or core_council.topic_council_active(state, topic):
            has_jobs = bool(self.runtime.jobs.topic_jobs(topic, chat))
            has_council = core_council.topic_council_active(state, topic)
            self.stop(state, chat, row, {})
            if has_jobs:
                done.append("停了在做的任务")
            if has_council:
                done.append("停了多模型讨论")
        records = sorted(topic_job_records(state, topic, chat_id=chat), key=lambda r: int(r.get("job_id") or 0))
        pending = [r for r in records if auto_retry.pending(r)]
        for record in pending:
            try:
                self.recover(state, chat, row, {"action": STOP_AUTO_RETRY, "job_id": record.get("job_id")})
            except ValueError as exc:
                self.runtime.log(f"web end topic={topic[:12]} auto retry #{record.get('job_id')} kept: {exc}")
        if pending:
            done.append("取消了自动重试")
        with resource_lock("web-ended-topic", f"{Path(state).resolve()}:{chat}:{topic}"):
            web_ended.mark(state, chat, topic, time.time())
        if dismissable():
            dismiss(state, chat, [topic], time.time(), "stopped")
        return "已终结" + (f"（{'，'.join(done)}）" if done else "") + "：不再算进要你处理，在话题里说一句就重新开始"

    # -- seen --------------------------------------------------------------------------------------------------------------

    def seen(self, state, chat, row, payload) -> str:
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        if is_butler_root(topic, chat):
            return "管家的对话没有“没看”的结果"
        return "已记为看过" if board_read.mark_seen(state, chat, topic, time.time()) else "已经记为看过"

    # -- topic_pin ---------------------------------------------------------------------------------------------------------

    def topic_pin(self, state, chat, row, payload) -> str:
        """置顶 on the page (v59, core/topic_pins.py): ``payload.pinned`` pins or unpins the owner's topic, ``payload.at`` (an unpin's
        撤销) puts it back where it was. Only the owner's own topics of his private chat: not the butler's, a project's lead, a 代答
        topic or a retired one. Failed when ``chat`` has LIMIT pinned already."""
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能置顶话题")
        topic = str(row.get("topic_key") or "")
        pinned = payload.get("pinned")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not isinstance(pinned, bool):
            raise ValueError("置顶还是取消置顶没说清")
        if pinned:
            data = read_object(topic_file(state, topic))
            if not data or data.get("chat_id") != chat:
                raise ValueError("这个话题不认识，或不在你的私聊里")
            found = projects.topic_project(state, topic)
            if is_butler_root(topic, chat) or (found is not None and found.role == projects.LEAD):
                raise ValueError("管家和负责人的对话不用置顶，在侧栏顶上和专项里")
            if data.get("proxy") or data.get("retired"):
                raise ValueError("这个话题不能置顶")
        changed = topic_pins.set_pin(state, chat, topic, pinned, at=payload.get("at"))
        if pinned:
            return "已置顶" if changed else "已经置顶了"
        return "已取消置顶" if changed else "本来就没置顶"

    # -- project_pin -------------------------------------------------------------------------------------------------------

    def project_pin(self, state, chat, row, payload) -> str:
        """置顶专项 on the page: ``payload.pinned`` pins or unpins the owner's project, ``payload.at`` (an unpin's 撤销) puts
        it back where it was. Pinned projects stay at the top and are exempted from 更早的专项 and automatic idle folding."""
        record = self.owned_project(state, chat, row, "置顶")
        if "coordinating" in record:
            raise ValueError("幕僚长不参与专项置顶")
        pinned = payload.get("pinned")
        if not isinstance(pinned, bool):
            raise ValueError("置顶还是取消置顶没说清")
        pid = str(record["id"])
        _, changed = projects.set_pin(state, pid, pinned, at=payload.get("at"))
        if pinned:
            return "已置顶专项" if changed else "这个专项已经置顶了"
        return "已取消置顶专项" if changed else "这个专项本来就没置顶"

    # -- project_expire ----------------------------------------------------------------------------------------------------

    def project_expire(self, state, chat, row, payload) -> str:
        record = self.owned_project(state, chat, row, "设置过期或恢复")
        expired = payload.get("expired")
        if not isinstance(expired, bool):
            raise ValueError("过期还是恢复没说清")

        def change(data):
            if expired:
                data["expired"] = True
            else:
                data.pop("expired", None)

        projects.update(state, record["id"], change, touch=False)
        return "已标记专项过期" if expired else "已恢复专项"

    # -- project_lane ------------------------------------------------------------------------------------------------------

    def project_lane(self, state, chat, row, payload) -> str:
        """切换专项主线/副线 on the page: ``payload.lane`` sets ``'main'`` or ``'side'`` and syncs member topics."""
        from covey.app import lane_routing
        from covey.core import lanes

        if not lanes.enabled():
            raise ValueError("主线/副线白天免打扰未开启（COVEY_SIDE_QUIET）")
        record = self.owned_project(state, chat, row, "切换主线/副线")
        if "coordinating" in record:
            raise ValueError("幕僚长跟随所协调专项的主副线")
        wanted = lanes.normalize(payload.get("lane"))
        if not wanted:
            raise ValueError("主线还是副线没说清（仅支持 main 或 side）")
        pid = str(record["id"])
        saved, changed = projects.set_lane(state, pid, wanted)
        lane_routing.sync_project_topics_lane(state, saved, wanted)
        label = lanes.label(wanted)
        return f"已切换为{label}" if changed else f"这个专项本来就是{label}"

    # -- topic_archive -----------------------------------------------------------------------------------------------------

    def topic_archive(self, state, chat, row, payload) -> str:
        """归档、取消归档或一键扫描闲置话题 (v60, core/web_archive.py & app/web_archive.py). Only the owner's private chat."""
        from covey.app import card_lanes, web_archive as app_web_archive
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能整理归档话题")
        archiver = getattr(self.env, "web_archive", None) or app_web_archive.WebArchive(
            self.runtime, self.env.topics, on_touch=self.on_touch)
        if payload.get("scan") is True:
            batch = archiver.run_scan(state, chat, by="owner", defer_backfill=True)
            if not batch:
                return "没有需要归档的闲置话题"
            batch_topics = list(batch.get("topics") or ())
            card_lanes.after_ack(lambda: archiver.ensure_batch_gists(state, chat, batch_topics))
            labels = "、".join((batch.get("labels") or ())[:6])
            more = f" 等 {len(batch_topics)} 个" if len(batch_topics) > 6 else f" 共 {len(batch_topics)} 个"
            return f"已归档闲置话题：{labels}{more}（后台补齐要点，批次 {batch['id']}）" if labels else f"已归档 {len(batch_topics)} 个闲置话题（批次 {batch['id']}）"
        undo_id = str(payload.get("undo_batch") or "").strip()
        if undo_id:
            batch = archiver.undo(state, undo_id)
            if batch is None:
                raise ValueError("找不到这批归档记录")
            n = len(batch.get("restored") or batch.get("topics") or ())
            return f"已撤销归档：恢复 {n} 个话题并记为保留"
        topic = str(row.get("topic_key") or "")
        archived = payload.get("archived")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not isinstance(archived, bool):
            raise ValueError("归档还是取消归档没说清")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        found = projects.topic_project(state, topic)
        if is_butler_root(topic, chat) or (found is not None and found.role == projects.LEAD) or data.get("proxy") or data.get("retired"):
            raise ValueError("这个话题不能归档")
        if archived and self.runtime.jobs.topic_jobs(topic, chat):
            raise ValueError("话题还在做，先停下或等这轮结束再归档")
        why = str(payload.get("why") or "").strip()
        changed = core_web_archive.set_archived(state, chat, topic, archived, by="owner", why=why)
        if archived:
            card_lanes.after_ack(lambda: archiver.ensure_single_gist(state, chat, topic))
            if self.on_touch is not None:
                self.on_touch(topic)
            return "已归档" if changed else "已经归档了"
        if self.on_touch is not None:
            self.on_touch(topic)
        return "已取消归档（后续不再自动归档）" if changed else "已记为保留（后续不再自动归档）"

    # -- forget ------------------------------------------------------------------------------------------------------------

    def forget(self, state, chat, row, payload) -> str:
        """One entry of a project's memory voided, as 删 on the project card does it (core/project_memory.py delete: a tombstone the lead's
        pack keeps for 30 days, so it is not noted again). Owner only (app/access.py is_owner)."""
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能作废专项记忆")
        pid = str(row.get("project_key") or payload.get("project_key") or "")
        record = self.project_in_chat(state, chat, {**row, "project_key": pid})
        pid, entry = str(record["id"]), str(payload.get("entry_id") or "")
        found = next((each for each in project_memory.live(state, record) if each["id"] == entry), None)
        if found is None or not project_memory.delete(state, pid, entry):
            raise ValueError("这条记忆已经不在了")
        return "已作废：" + found["text"][:40]

    # -- memory_fix --------------------------------------------------------------------------------------------------------

    def memory_fix(self, state, chat, row, payload) -> str:
        """The owner's correction of one line of a project's memory (data contract v31): ``what`` ``scope`` (the conditions in ``applies``),
        ``once`` (a 当前决定 for this time only) or ``confirm`` (a 长期约定 the owner says holds; its origin this operation, ``web-<op_id>``),
        through app/project_context.py ``fix_memory``, the owner's alone. Like ``forget`` it is the owner's private chat's project; a topic's
        own memory has no correction here yet."""
        from covey.app import project_context
        pid = str(row.get("project_key") or payload.get("project_key") or "")
        if not pid and (row.get("topic_key") or payload.get("topic_key")):
            raise ValueError("话题记忆的纠正还不支持")
        if not projects.valid_id(pid):
            raise ValueError("没有专项编号")
        record = projects.read_record(state, pid)
        if not record or record.get("chat_id") != chat:
            raise ValueError("这个专项不认识，或不在你的私聊里")
        entry, what = str(payload.get("entry_id") or ""), str(payload.get("what") or "")
        applies = payload.get("applies") if isinstance(payload.get("applies"), str) else ""
        owner = self.runtime.access.is_owner(self.runtime.owner_open_id or "")
        found = project_context.fix_memory(state, pid, entry, what, owner=owner is True, message_id=PREFIX + str(row.get("op_id")),
                                           applies=applies)
        words = {"scope": "已改适用范围", "once": "已改成只限这一次", "confirm": "已确认为长期约定"}.get(what, "已纠正")
        return f"{words}：{str(found.get('text') or '')[:40]}"

    # -- stop --------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _latest_recent_ended(records: list, now: float, window: float = 60.0) -> dict | None:
        """Return the topic's newest run job record when that latest turn finished within ``window`` seconds of ``now``."""
        ran = [r for r in records if r.get("status") in board_read.BOARD_RESULTS and not board_read.unrun(r)]
        if not ran:
            return None
        latest = max(ran, key=board_read.job_number)
        timings = timings_of(latest)
        for stage in ("execution_finished", "delivered"):
            at = timings.get(stage)
            if isinstance(at, (int, float)) and not isinstance(at, bool):
                return latest if 0.0 <= now - float(at) <= window else None
        return None

    def stop(self, state, chat, row, payload) -> str:
        if payload.get("collab"):
            return self.stop_collab(state, chat, str(payload.get("collab")))
        from covey.app import runner_ipc
        topic = str(row.get("topic_key") or "")
        lead = projects.lead_record(state, topic, chat)
        was_lead_paused = bool(lead and lead.get("lead_wakes_paused"))
        if lead:
            from covey.app.butler_projects import lead_target
            target = lead_target(self.env, lead)
            if target is None:
                raise ValueError("这个专项的负责人话题读不到")
            app, ctx = target
            project_loop.pause_lead_wakes(state, lead["id"])
        else:
            app, ctx = self.topic(state, chat, topic, allow_butler=True)
        family = self._butler_family(topic, chat)
        filed = [(member, each) for member in family for each in self.runtime.jobs.topic_jobs(member, chat)]
        target_job_id = self._target_job_id(payload)
        # The task at work, as a supplement takes it: not the newest of all, which with a message queued behind it took the queued one
        # out and let the task the owner looked at go on (T1130).
        if target_job_id is not None:
            matched = [(member, each) for member, each in filed if int(each.job_id) == target_job_id]
            if matched:
                actual, job = matched[0]
            else:
                record = next((each for member in family
                               for each in topic_job_records(state, member, chat_id=chat, job_id=target_job_id)), None)
                if (record is not None and record.get("status") == "cancelled"
                        and record.get("cancel_requested_by") in look.OWNER_STOPS):
                    return f"#{target_job_id} 已经停下"  # Asked twice, or done again after a restart cut its first try off.
                other = supplement_target_of([each for _, each in filed], job_stage)
                if other is not None:
                    raise ValueError(f"那一轮（#{target_job_id}）已经结束，未停止当前任务 #{other.job_id}")
                actual, job = topic, None
        else:
            job = supplement_target_of([each for _, each in filed], job_stage)
            actual = next((member for member, each in filed if each is job), topic)

        def _member_waits(member: str) -> bool:
            return self.asking(state, chat, member) or any(
                record.get("status") == "waiting_user" for record in topic_job_records(state, member, chat_id=chat)
            )

        if job is None and len(family) > 1 and not _member_waits(actual):
            found_waiting = next((member for member in family[1:] if _member_waits(member)), None)
            if found_waiting is not None:
                actual = found_waiting
        if actual != topic:
            app, ctx = self.butler_line(state, chat, actual, row)
            topic = actual
        records = topic_job_records(state, topic, chat_id=chat)
        waiting = self.asking(state, chat, topic) or any(
            record.get("status") == "waiting_user" for record in records)
        cancelled_retries = 0
        for record in records:
            if auto_retry.pending(record):
                owner = getattr(self.env.topics, "apps", {}).get(record.get("backend")) or app
                stop_fn = getattr(getattr(owner, "controls", None), "stop_auto_retry", None)
                if callable(stop_fn) and record.get("job_id"):
                    stop_fn(ctx, chat, int(record["job_id"]))
                    if (find_job_record(state, record["key"]) or {}).get("auto_retry_state") == "cancelled":
                        cancelled_retries += 1
                elif auto_retry.cancel(None, ctx, record, "stopped"):
                    cancelled_retries += 1
        from covey.app.launch import close_open_launches
        from covey.app import invited_subagents, model_council as app_council
        from covey.core import subagents as core_subagents
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        stopped_subs = invited_subagents.stop_topic_subagents(state, topic, on_update=touch)
        stopped_orphans = 0
        if job is None:
            closed_orphans = core_subagents.reconcile_orphan_subagents(
                state,
                topic_id=topic,
                grace_seconds=0,
                include_rollout=True,
                end_reason="web_stop",
                reason="你在网页上停了这个话题，已清理未结束的子 Agent 状态",
            )
            stopped_orphans = len(closed_orphans)
            if stopped_orphans > 0 and touch is not None:
                touch()
        stopped_councils = app_council.stop_topic_councils(state, topic, env=self.env, ctx=ctx, on_update=touch)
        starts = bool(board_read.launch_card(state, topic, chat))
        if (job is None and not waiting and not starts and stopped_subs == 0
                and stopped_orphans == 0 and stopped_councils == 0 and cancelled_retries == 0):
            if lead and not was_lead_paused:
                return "已暂停负责人自动开轮；给负责人发消息可继续"
            recent = self._latest_recent_ended(records, time.time())
            if recent is not None:
                if self.on_touch is not None:
                    self.on_touch(topic)
                word = turn_words.RESULTS.get(str(recent.get("status") or ""), "已结束")
                return f"上一轮任务 #{recent.get('job_id')} 刚结束（{word}），正在刷新页面状态"
            if lead:
                raise ValueError("这个负责人现在没有在做、排队或等你回答的任务（自动开轮已暂停）")
            raise ValueError("这个话题现在没有在做、排队或等你回答的任务")
        said = []
        if cancelled_retries > 0:
            said.append("已取消待执行的自动重试")
        if stopped_subs > 0:
            said.append(f"已停止 {stopped_subs} 个受邀子 Agent")
        if stopped_orphans > 0:
            said.append(f"已清理 {stopped_orphans} 个残留子 Agent 状态")
        if stopped_councils > 0:
            said.append(f"已停止 {stopped_councils} 场多模型讨论")
        if job is not None:
            now_mono = time.monotonic()
            # Prune old entries so the dict stays tiny.
            if len(self._stop_forwarded) > 64:
                self._stop_forwarded = {k: v for k, v in self._stop_forwarded.items() if now_mono - v < 60.0}
            last_fwd = self._stop_forwarded.get(int(job.job_id), 0.0)
            if job.cancel_event.is_set() or (last_fwd and now_mono - last_fwd < 12.0):
                said.append(f"任务 #{job.job_id} 已在停止中，请稍候")
            else:
                message = PREFIX + str(row.get("op_id"))
                remember_topic_message(state, topic, chat, message)
                stop_ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
                action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(job.job_id), "message_id": job.message_id, "by": "web"}
                click = {"chat_id": chat, "message_id": message, "event_id": f"web-stop-{row.get('op_id')}",
                         "operator_id": self.runtime.owner_open_id or "", "action_value": action}
                if runner_ipc.forward_card_action(self.runtime, stop_ctx, click, action):
                    self._stop_forwarded[int(job.job_id)] = now_mono
                    said.append(f"已转给任务进程停止 #{job.job_id}")
                else:
                    app.controls.cancel_reply_job_from_card(stop_ctx, action, chat, message)
                    self._stop_forwarded[int(job.job_id)] = now_mono
                    said.append(f"已请求停止 #{job.job_id}")
                # What runs next all the same: the page waits for #N to stop, not for the topic to be idle (Neon review #6, T1130).
                later = sum(1 for each in self.runtime.jobs.topic_jobs(topic, chat) if each is not job and job_stage(each) == "queued"
                            and not getattr(each, "cancelled_before_start", False))
                if later:
                    said.append(f"后面还有 {later} 条排着的消息会接着做")
        if waiting:
            from covey.app import binding
            binding.retire_open_questions(self.env.topics, app, ctx, chat, reason="web_stop", job_status="cancelled", by="web",
                                          message=WEB_STOP_NOTE)
            said.append("等你回答的题已收掉")
        if starts and close_open_launches(ctx, chat, getattr(self.env, "messenger", None), WEB_STOP_NOTE):
            said.append("没开工的启动卡已收掉")
        if lead:
            said.append("已暂停负责人自动开轮；给负责人发消息可继续")
        if self.on_touch is not None:
            self.on_touch(topic)
        return "；".join(said)

    # -- v63 atomic long-wait rescue: stop_and_retry & stop_and_switch -----------------------------------------------------

    STOP_WAIT_SECONDS = 5.0
    STOP_WAIT_POLL = 0.05

    def _capture_owner_prompt(self, state: Path, chat: str, topic: str, job_id=None) -> str:
        """Read the latest owner prompt for ``topic`` before stopping so retry/switch can re-submit without retyping."""
        records = topic_job_records(state, topic, chat_id=chat)
        picked = None
        want = str(job_id or "").strip()
        if want:
            picked = next((r for r in reversed(records) if str(r.get("job_id") or "") == want), None)
        if picked is None:
            picked = next((r for r in reversed(records) if r.get("status") in RUNNING), None)
        if picked is None and records:
            picked = records[-1]
        if isinstance(picked, dict):
            text = str(picked.get("user_text") or "").strip()
            if text:
                return text
        try:
            hist = topic_file(state, topic).parent / "history.jsonl"
            if hist.is_file():
                for line in reversed(hist.read_text(encoding="utf-8", errors="replace").splitlines()):
                    if not line.strip():
                        continue
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict) and entry.get("role") == "user":
                        content = str(entry.get("content") or "").strip()
                        if content:
                            return content
        except OSError:
            pass
        return ""

    def _wait_topic_idle(self, state: Path, chat: str, topic: str, *, timeout: float | None = None) -> bool:
        """Wait up to ``timeout`` seconds (default 5s) for the topic's active task to settle after stop."""
        from covey.app import binding
        limit = self.STOP_WAIT_SECONDS if timeout is None else float(timeout)
        deadline = time.monotonic() + max(0.0, limit)
        while True:
            live_in_mem = [j for j in self.runtime.jobs.topic_jobs(topic, chat)
                           if job_stage(j) != "ended" and not getattr(j, "cancelled_before_start", False)]
            if not live_in_mem and not binding.active_task(self.env.topics, state, topic):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self.STOP_WAIT_POLL)

    def stop_and_retry(self, state, chat, row, payload) -> str:
        """v63 atomic rescue: stop the running turn (through JOB_TRANSITIONS), wait <=5s for exit, and resend the
        owner's previous prompt in the same ``topic:<key>`` lane."""
        if not self.runtime.access.is_owner(self.runtime.owner_open_id or ""):
            raise ValueError("只有主人能执行停并重试")
        topic = str(row.get("topic_key") or "").strip()
        if not topic:
            raise ValueError("缺少话题编号")
        resend = payload.get("resend_prompt", True) is not False
        prompt_text = self._capture_owner_prompt(state, chat, topic, payload.get("job_id")) if resend else ""
        try:
            self.stop(state, chat, row, {})
        except ValueError as exc:
            if not (resend and prompt_text):
                raise
            self.runtime.log(f"web stop_and_retry stop note topic={topic[:12]}: {exc}")
        if not self._wait_topic_idle(state, chat, topic):
            raise ValueError("已请求停止当前轮，但 5 秒内尚未完全退出，请稍候再重试")
        if not resend:
            if self.on_touch is not None:
                self.on_touch(topic)
            return "已停止当前轮"
        if not prompt_text:
            raise ValueError("已停止当前轮，但未找到上一条原话，请在输入框重新发送")
        retry_row = {**row, "kind": "say", "op_id": f"{row.get('op_id')}-retry"}
        self.say(state, chat, retry_row, {"text": prompt_text})
        if self.on_touch is not None:
            self.on_touch(topic)
        return "已停止当前轮并保留原话重新提交"

    def stop_and_switch(self, state, chat, row, payload) -> str:
        """v63 atomic rescue: stop the running turn (through JOB_TRANSITIONS), wait <=5s for exit, switch the topic's
        harness/model/effort, and optionally re-submit the owner's previous prompt."""
        from covey.app import web_switch
        if not self.runtime.access.is_owner(self.runtime.owner_open_id or ""):
            raise ValueError("只有主人能换配置")
        topic = str(row.get("topic_key") or "").strip()
        if not topic:
            raise ValueError("缺少话题编号")
        if is_butler_root_or_track(topic, chat):
            raise ValueError("管家请直接在配置栏切换模型（无需中断当前轮）")
        resend = payload.get("resend_prompt", True) is not False
        sw_payload = dict(payload)
        if not sw_payload.get("model") and sw_payload.get("target_model"):
            sw_payload["model"] = sw_payload["target_model"]
        if not sw_payload.get("harness") and sw_payload.get("target_harness"):
            sw_payload["harness"] = sw_payload["target_harness"]

        # Project lead topics keep their dedicated pending-switch + stop-settle flow.
        if projects.lead_record(state, topic, chat):
            msg = web_switch.lead_stop_and_switch(
                self.env, row.get("op_id"), chat, topic, {**sw_payload, "mode": "stop_and_switch", "force": True},
                stop_fn=lambda: self.stop(state, chat, row, {}),
            )
            if self.on_touch is not None:
                self.on_touch(topic)
            return msg

        prompt_text = self._capture_owner_prompt(state, chat, topic, payload.get("job_id")) if resend else ""
        try:
            self.stop(state, chat, row, {})
        except ValueError as exc:
            self.runtime.log(f"web stop_and_switch stop note topic={topic[:12]}: {exc}")
        if not self._wait_topic_idle(state, chat, topic):
            raise ValueError("已请求停止当前轮，但 5 秒内尚未完全退出，请稍候后再切换模型")
        switch_msg = web_switch.switch(self.env, row.get("op_id"), chat, topic, sw_payload)
        if resend and prompt_text:
            resend_row = {**row, "kind": "say", "op_id": f"{row.get('op_id')}-resend"}
            self.say(state, chat, resend_row, {"text": prompt_text})
            if self.on_touch is not None:
                self.on_touch(topic)
            return f"{switch_msg}；已保留原话重新提交"
        if self.on_touch is not None:
            self.on_touch(topic)
        return switch_msg

    def stop_collab(self, state, chat, collab_id) -> str:
        """Only the collaboration ``collab_id`` stopped (``Collaboration.stop``): its asks waiting or running and its continuation turn;
        the integrator's own task and everything a helper does stay. Never the plain stop of the integrator's topic."""
        gateway = self.collab_ready()
        record = collab_records.read(state, collab_id)
        if not record or record.get("chat_id") != chat:
            raise ValueError("找不到这次协作")
        if record.get("state") != collab.OPEN:
            return "这次协作已经" + ("停了" if record.get("state") == collab.CANCELLED else "做完了") + "，没有要停的"
        live = [ask for ask in record.get("asks") or () if ask.get("state") in (collab.CHECKING, collab.QUEUED, collab.TAKEN)]
        reply = any(each.get("state") == "queued" for each in record.get("replies") or ())
        gateway.stop(self.collab_ctx(state, chat, str((record.get("integrator") or {}).get("key") or "")), collab_id, by="web")
        parts = [f"{len(live)} 次咨询" if live else "", "汇总方的续接轮" if reply else ""]
        return "已停止这次协作" + (f"（停了 {'、'.join(part for part in parts if part)}）" if live or reply else "") + "：各话题手上别的工作没有动"

    # -- recover -----------------------------------------------------------------------------------------------------------

    def login(self, state, chat, row, payload) -> str:
        if self.web_login is None:
            raise ValueError("这个 Covey 不能发网页登录确认卡")
        return self.web_login.send(state, chat, self.env.profile, payload)

    def recover(self, state, chat, row, payload) -> str:
        """检查并继续 (``action`` continue, and retry: 现在重试), 看原因 (diagnose), 拆小再试 (split) and 停止自动重试 (stop_auto_retry) of
        the task ``job_id`` of the row's topic, as the buttons of its task card do (data contract v33): the same calls
        (app/task_controls.py retry_topic, which redelivers a saved result or question instead of running the model again when the
        record says so; app/submission.py queue_follow_up; app/task_controls.py stop_auto_retry), in the context an automatic retry
        runs in (app/auto_retry.py retry_context: a topic's, the butler's or a lead's). Only what the record allows now
        (core/failure.py failure_view's actions; continue and retry also while an automatic retry is pending: it runs at once and
        the scheduled one is dropped, never both), and continue not on a task from before the topic's latest 换配置 (a card's
        click is refused the same way, app/card_routing.py job_route). Done when something was started or sent, else failed with
        why not, nothing done: the topic has a task at work, the task went on already, a second click (the op ledger keeps an
        op_id from running twice, and a task once retried is not retried again)."""
        topic, action = str(row.get("topic_key") or ""), str(payload.get("action") or "")
        if action not in RECOVER_ACTIONS:
            raise ValueError(f"不认识的恢复操作：{action[:20]}")
        job_id = str(payload.get("job_id") or "").strip()
        if not job_id.isdigit():
            raise ValueError("没有任务编号")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat or data.get("retired"):
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        record = next((each for each in topic_job_records(state, topic, chat_id=chat) if str(each.get("job_id")) == job_id), None)
        if record is None:
            raise ValueError(f"这个话题里没有任务 #{job_id}")
        offered = (failure.failure_view(record) or {}).get("actions") or []
        if action == failure.RETRY and action in offered and stale_job_card(data, record):
            return self.retry_switched(state, chat, row, topic, data, record)
        app = getattr(self.env.topics, "apps", {}).get(record.get("backend"))
        if app is None:
            raise ValueError("这个任务的 Harness 现在不可用")
        try:
            ctx = auto_retry.retry_context(app, record, auto_retry.record_topic(app, record))
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("这个话题现在读不到，没有执行") from None
        if ctx.topic_id != topic:
            raise ValueError("这个话题现在读不到，没有执行")
        message, pending = RECOVER_PREFIX + str(row.get("op_id")), auto_retry.pending(record)
        if action == STOP_AUTO_RETRY:
            if not pending:
                raise ValueError(f"任务 #{job_id} 没有待执行的自动重试")
            app.controls.stop_auto_retry(ctx, chat, int(job_id))
            if (find_job_record(state, record["key"]) or {}).get("auto_retry_state") != "cancelled":
                raise ValueError("自动重试已经开始，没有停下；要停在跑的那一轮，点它的停止")
            return "已停止自动重试；要接着做时点「检查并继续」"
        if action in (failure.CONTINUE, failure.RETRY):
            if record.get("retried_by"):  # 检查并继续 on its card, an automatic retry or another click went first.
                moved = find_job_record(state, str(record["retried_by"])) or {}
                raise ValueError(f"这一轮已经接着做了（任务 #{moved.get('job_id') or '?'}），没有再开一次")
            if not pending and not {failure.CONTINUE, failure.RETRY} & set(offered):
                raise ValueError("这一轮现在不能接着做" + ("：结果已经发出" if record.get("delivery_ok") else ""))
            if stale_job_card(data, record):
                raise ValueError("话题之后换过配置，这一轮不能再接着做；在话题里说一句，就按新配置开下一轮")
            said = app.controls.retry_topic(ctx, chat, message, job_id=int(job_id))
            after = find_job_record(state, record["key"]) or {}
            moved = after.get("retried_by") and after.get("retried_by") != record.get("retried_by")
            sent = any(after.get(name) is True and record.get(name) is not True for name in ("delivery_ok", "question_delivery_ok"))
            if moved or sent:
                return said
            raise ValueError(said)
        if action not in offered:
            raise ValueError("这一轮现在没有这一步可做")
        said, started = app.submission.follow_up_job(ctx, chat, message, int(job_id), action)
        if said or started is None:
            raise ValueError(said or "这一步没有排上，话题里有说明")
        return f"{RECOVER_DONE[action]}（任务 #{started}）"

    def retry_switched(self, state, chat, row, topic, data, record) -> str:
        """现在重试 on a task from before its topic's latest 换配置: its words run again as a new turn on the topic's binding now,
        in the context an automatic retry builds (app/auto_retry.py retry_context: a topic's, or a lead's, which has no root
        message and is no card target), never on the switched-away model. Refused while the topic has a task at work, or once the
        task went on (``retried_by``)."""
        app = getattr(self.env.topics, "apps", {}).get(str(data.get("harness_id") or ""))
        if app is None:
            raise ValueError("话题现在的 Harness 不可用，没有执行")
        try:
            ctx = auto_retry.retry_context(app, record, data)
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("这个话题现在读不到，没有执行") from None
        if ctx.topic_id != topic:
            raise ValueError("这个话题现在读不到，没有执行")
        with topic_lock(ctx):
            original = find_job_record(state, record["key"]) or {}
            if original.get("retried_by"):
                moved = find_job_record(state, str(original["retried_by"])) or {}
                raise ValueError(f"这一轮已经接着做了（任务 #{moved.get('job_id') or '?'}），没有再开一次")
            if self.runtime.jobs.topic_jobs(topic, chat):
                raise ValueError("本话题还有运行或排队的任务，请完成或停止后再重试")
            text = str(original.get("user_text") or "").strip()
            if not text:
                raise ValueError("这一轮没有记下原话：在话题里说一句，就按新配置开下一轮")
            message = RECOVER_PREFIX + str(row.get("op_id"))
            remember_topic_message(state, topic, chat, message)
            job = app.submission.enqueue_chat_job(
                ctx, text, chat, message,
                prompt_content=original.get("prompt_text") or text, sender_id=original.get("sender_id") or "",
                source=original.get("turn_source"), read_only=bool(original.get("read_only")),
                policy_retry=original.get("policy_retry"))
            if job is None:
                raise ValueError("按当前配置重试没有排上，话题里有说明")
            upsert_job_record(state, record["key"], retried_by=job.message_id)
        return f"已按话题现在的配置重新开始（任务 #{job.job_id}）"

    # -- tidy --------------------------------------------------------------------------------------------------------------

    def tidy(self, state, chat, row, payload) -> str:
        """整理专项 from the page (app/project_tidy.py start): ``scope`` empty for all, else a project id or a word. done with
        已开始整理，结果发到私聊, or with how far the one running has got (正在整理（12/40））; off, ``failed``."""
        from covey.core import project_proposals

        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能整理专项")
        tidy = getattr(self.env, "tidy", None)
        if tidy is None or not project_proposals.enabled():
            raise ValueError("整理专项没有开（COVEY_PROJECT_TIDY）")
        words = tidy.start(origin="web", scope=" ".join(str(payload.get("scope") or "").split())[:40])
        if words != project_proposals.STARTED_WORDS and not words.startswith(project_proposals.BUSY_PREFIX):
            raise ValueError(words)
        return words

    def tidy_decide(self, state, chat, row, payload) -> str:
        """好 or 不用 on one suggestion of the 整理专项 panel (data contract v16): ``proposal`` its id, ``choice`` ok or decline, through
        the click of its card (app/project_tidy.py web_decide), which is redrawn the same. done says what came of it (已拆出专项「…」),
        failed why nothing was done."""
        from covey.core import project_proposals

        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能整理专项")
        tidy = getattr(self.env, "tidy", None)
        if tidy is None or not project_proposals.enabled():
            raise ValueError("整理专项没有开（COVEY_PROJECT_TIDY）")
        choice = str(payload.get("choice") or "")
        if choice not in ("ok", "decline"):
            raise ValueError("choice 只能是 ok 或 decline")
        done, words = tidy.web_decide(str(payload.get("proposal") or "")[:64], choice)
        if not done:
            raise ValueError(words)
        return words

    # -- settings ----------------------------------------------------------------------------------------------------------

    def settings(self, state, chat, row, payload) -> str:
        """One change on the page's 设置 (app/web_settings.py ``change``), as the owner app/access.py knows; the card's receipt."""
        return self.web_settings.change(payload, self.runtime.access.is_owner(self.runtime.owner_open_id or ""))

    # -- reopen ------------------------------------------------------------------------------------------------------------

    # -- 专项的收尾、停止 (data contract v34) -------------------------------------------------------------------------------

    def project_in_chat(self, state, chat, row) -> dict:
        pid = str(row.get("project_key") or "")
        if not projects.valid_id(pid):
            raise ValueError("没有专项编号")
        record = projects.read_record(state, pid)
        if not record or record.get("chat_id") != chat:
            raise ValueError("这个专项不认识，或不在你的私聊里")
        return record

    @staticmethod
    def check_delegation(record):
        if "coordinating" in record and (not record["coordinating"] or record.get("expired")):
            raise ValueError("历史幕僚长委托只供回顾，请重新点名交办")

    def owned_project(self, state, chat, row, what) -> dict:
        """The record of the row's project, the owner's (app/access.py is_owner) and in his chat; ValueError says why not."""
        record = self.project_in_chat(state, chat, row)
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError(f"只有主人能{what}专项")
        return record

    def project_stop(self, state, chat, row, payload) -> str:
        """停止 of a project from the page: what 停止专项 on its 专项卡 does to one that is on (``ACTIVE``: app/project_clicks.py
        stop_project) and what 停 on its pause card does to one a guard paused and put to the owner (``project_loop.answer_pause``):
        停住 as the owner's stop, the lead's and the member topics' queued and running tasks asked to stop (stop source ``web``, the
        owner's own). Any other state, or the pause card's choice made already, says why and does nothing."""
        record = self.owned_project(state, chat, row, "停止")
        self.check_delegation(record)
        pid, name = str(record["id"]), str(record.get("name") or "专项")[:30]
        ask = record.get("pause_ask") if isinstance(record.get("pause_ask"), dict) else None
        is_steward = "coordinating" in record
        if record.get("state") == projects.ACTIVE:
            try:
                projects.set_state(state, pid, projects.PAUSED, projects.OWNER_STOP)
            except ValueError:  # The lead, a guard or a click moved it first.
                raise ValueError("本次跟进刚变了状态，没有停：刷新后再看" if is_steward
                                 else f"专项「{name}」刚变了状态，没有停：刷新后再看") from None
        elif record.get("state") == projects.PAUSED and ask is not None and not ask.get("choice"):
            outcome = project_loop.answer_pause(state, pid, "stop")
            if outcome != "ok":
                raise ValueError(project_clicks.ASK_REFUSED[outcome].format(name=name))
        else:
            done_word = "做完" if record.get("state") == projects.DONE else ("暂停" if is_steward else "停住")
            raise ValueError(f"本次跟进已经是{done_word}的，没有要停的" if is_steward
                             else f"专项「{name}」已经是{done_word}的，没有要停的")
        lead, stopped = str(record.get("lead_topic_id") or ""), 0
        try:
            app, ctx = self.topic(state, chat, lead)
            stopped = project_clicks.stop_tasks(app.controls, ctx, [lead, *(record.get("threads") or ())], chat,
                                                PREFIX + str(row.get("op_id") or ""), by="web")
        except ValueError:  # No lead topic to stop from (gone): the project is 停住 all the same.
            pass
        if "coordinating" in record:
            return "已暂停本次跟进"
        return f"已停住专项「{name}」，已请 {stopped} 个任务停下（在跑的命令可能要过一会儿才停）。要继续，点「继续」"

    def project_finish(self, state, chat, row, payload) -> str:
        """收尾 of a project from the page: the owner's choice of 收尾 its lead acts on, as on the pause card (``answer_pause`` and the
        lead's ``owner_choice`` receipt, ``pause_receipt``) when a guard's pause was put to him, else the same receipt in words
        of his own choosing on a project that is on (the lead sums up and calls project_finish). The lead's own gates go first
        and refuse with their reason, nothing done: a member topic running or waiting for the owner (app/project_lead.py
        live_members), the 目标检查表 or 协作 gaps not dealt with (app/project_tools.py checklist_gate)."""
        record = self.owned_project(state, chat, row, "收尾")
        self.check_delegation(record)
        pid, name = str(record["id"]), str(record.get("name") or "专项")[:30]
        if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError(f"专项「{name}」已经{'做完' if record.get('state') == projects.DONE else '取消'}了，不用再收尾")
        live = project_lead.live_members(state, record)
        if live:
            raise ValueError(f"还有话题在做或等你（{'、'.join(live)}），不能收尾：等它们结束，或先处理掉")
        unmet, _, _ = project_tools.checklist_gate(state, record)
        if unmet:  # The reason as the lead gets it, without the steps the lead is told to take.
            raise ValueError(unmet.removesuffix(project_tools.FINISH_NEXT) + "等负责人补齐，或在专项里告诉它哪些不要了")
        ask = record.get("pause_ask") if isinstance(record.get("pause_ask"), dict) else None
        if record.get("state") == projects.PAUSED and ask is not None and not ask.get("choice"):
            outcome = project_loop.answer_pause(state, pid, "finish")
            if outcome != "ok":
                raise ValueError(project_clicks.ASK_REFUSED[outcome].format(name=name))
            project_loop.pause_receipt(state, pid, "finish", (projects.read_record(state, pid) or {}).get("pause_ask") or {})
        else:
            projects.update(state, pid, lambda data: project_loop.owner_finish(state, data))
            project_lead.add_receipt(state, pid, "owner_choice",
                                     WEB_FINISH + (project_loop.CHOICE_CHECKLIST if turn_source.enabled() else ""))
        if record.get("coordinating"):
            return "已解除幕僚长的委托，请它总结收尾；原专项继续按各自进度执行"
        return f"已请负责人收尾专项「{name}」：它会总结做完了什么、还有什么没做完，再结束这个专项"

    def steward_append(self, state, chat, row, payload) -> str:
        """主人从网页向已有正在跟进的幕僚长追加 1 个及以上在做的普通专项。"""
        if not self.runtime.access.is_owner(self.runtime.owner_open_id):
            raise ValueError("只有主人能交办幕僚长")
        record = self.owned_project(state, chat, row, "追加跟进专项")
        targets = payload.get("targets")
        note = steward.validate_room_note(payload.get("note"))
        added_scope, added_targets = steward.append_scope_ids(state, chat, record, targets)
        updated = steward.apply_append(state, chat, record["id"], added_scope, added_targets)
        names = "、".join(f"{item['id']}「{item['name']}」" for item in added_targets)
        receipt = f"主人追加交办了以下专项：{names}" + (f"（交办说明：{note}）" if note else "") + "。请核对进展并纳入跟进。"
        project_lead.add_receipt(state, record["id"], "owner_choice", receipt)
        lead_topic = str(updated.get("lead_topic_id") or record.get("lead_topic_id") or "")
        if self.on_touch is not None and lead_topic:
            self.on_touch(lead_topic)
        self.runtime.log(f"web steward_append steward={record['id'][:8]} added={','.join(added_scope)}")
        return "已追加跟进：" + "、".join(f"「{item['name']}」" for item in added_targets)

    def project_join(self, state, chat, row, payload) -> str:
        """主人把话题收进专项 from the page (data contract v38): ``topic_key`` an ordinary topic of his private chat taken into the project
        ``project_key`` by app/project_members.py join_topic, ``by`` owner (its running turn goes on, a question it waits on stays his,
        the lead gets a ``joined`` receipt, a project folded away opens again), then its cards marked 已归进 · 移出 as a join of
        整理专项 marks them. A topic the owner took out of a project before is his to take in again (整理专项's ``never_auto`` keeps
        only the automatic joins away). Refused, nothing done: a project that is over, the butler's or a lead's topic, a topic of
        another project (moving between projects is not done from the page); one already in it says so, done."""
        record = self.owned_project(state, chat, row, "把话题收进")
        from covey.app.project_members import check_destination, join_topic

        check_destination(record)
        pid, name = str(record["id"]), str(record.get("name") or "专项")[:30]
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError(f"专项「{name}」已经{'做完' if record.get('state') == projects.DONE else '取消'}了，不能再收话题")
        found = projects.topic_project(state, topic)
        other = str((projects.read_record(state, found.id) or {}).get("name") or "另一个专项")[:30] if found is not None else ""
        if found is not None and found.role == projects.LEAD:  # A lead is of the butler's family too (core/butler.py).
            raise ValueError(f"这是专项「{other}」的负责人话题，不能收进专项")
        if is_butler_topic(topic, chat):
            raise ValueError("管家的对话不能收进专项")
        self.topic(state, chat, topic)  # The owner's, known, not retired.
        if read_object(topic_file(state, topic)).get("proxy"):
            raise ValueError("代答话题不能收进专项")
        if found is not None and found.id == pid:
            return f"这个话题已经在专项「{name}」里了"
        if found is not None:
            raise ValueError(f"这个话题已经在专项「{other}」里，网页上不能在专项之间移动")
        join_topic(state, pid, topic, why=WEB_JOIN_WHY, by="owner", log=self.runtime.log)  # ValueError: the project ended meanwhile.
        tidy = getattr(self.env, "tidy", None)
        if tidy is not None:
            tidy.show_joined(topic, pid)
        self.runtime.log(f"web project_join topic={topic[-8:]} project={pid[:8]}")
        return f"已收进专项「{name}」，负责人会看到"

    def project_move(self, state, chat, row, payload) -> str:
        """主人把话题从一个专项移到另一个专项 from the page: ``topic_key`` moved atomically from its current project to
        ``project_key`` via app/project_members.py ``move_topic`` (no intermediate unassigned state, no 整理专项 ``never_auto``).
        Optional ``payload.from_project`` checks the topic has not moved elsewhere meanwhile. Held triage questions for the
        source project are escalated to the owner immediately; Feishu cards are redrawn for the new project."""
        record = self.owned_project(state, chat, row, "把话题移入")
        from covey.app.project_members import check_destination

        check_destination(record)
        to_pid, to_name = str(record["id"]), str(record.get("name") or "专项")[:30]
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError(f"专项「{to_name}」已经{'做完' if record.get('state') == projects.DONE else '取消'}了，不能移入话题")
        found = projects.topic_project(state, topic)
        other = str((projects.read_record(state, found.id) or {}).get("name") or "原专项")[:30] if found is not None else ""
        if found is not None and found.role == projects.LEAD:
            raise ValueError(f"这是专项「{other}」的负责人话题，不能移动")
        if is_butler_topic(topic, chat):
            raise ValueError("管家的对话不能移动")
        self.topic(state, chat, topic)  # The owner's, known, not retired (refuses peer topics too).
        if read_object(topic_file(state, topic)).get("proxy"):
            raise ValueError("代答话题不能移动")
        if found is None:
            raise ValueError("这个话题现在不在任何专项里，请直接拖进专项")
        if found.id == to_pid:
            return f"这个话题已经在专项「{to_name}」里了"
        wanted_from = str(payload.get("from_project") or "").strip()
        if wanted_from and wanted_from != found.id:
            raise ValueError(f"这个话题已经不在原专项里了（现在在专项「{other}」），请刷新后再试")
        src = projects.read_record(state, found.id)
        if not src or src.get("chat_id") != chat:
            raise ValueError("原专项记录不存在或不属于当前会话")
        from_name = str(src.get("name") or "原专项")[:30]
        if src.get("state") not in (projects.ACTIVE, projects.PAUSED):
            raise ValueError(f"来源专项「{from_name}」已经{'做完' if src.get('state') == projects.DONE else '取消'}了，不能移出话题")
        from covey.app import triage as triage_flow
        from covey.app.project_members import move_topic

        moved = move_topic(state, found.id, to_pid, topic, by="owner", log=self.runtime.log)
        esc = triage_flow.escalate_moved(self.env, topic, found.id, from_name, to_name)
        tidy = getattr(self.env, "tidy", None)
        if tidy is not None:
            tidy.show_joined(topic, to_pid)
        self.runtime.log(
            f"web project_move topic={topic[-8:]} from={found.id[:8]} to={to_pid[:8]} "
            f"checklist={len(moved.affected_checklist)} escalated_sent={esc.sent} escalated_pending={esc.pending}"
        )
        msg = f"已从专项「{from_name}」移到「{to_name}」，两边负责人都会看到"
        if moved.affected_checklist:
            ids = "、".join(it["id"] for it in moved.affected_checklist)
            msg += f"；原专项检查表条目 {ids} 需改派"
        if esc.sent and esc.pending:
            msg += f"；原专项分流中的问题部分已转给你处理，另有 {esc.pending} 个卡片暂未送出，请在话题里重新投递"
        elif esc.sent:
            msg += "；原专项分流中的问题已转给你处理"
        elif esc.pending:
            msg += "；原专项分流中的问题已撤回分流，但卡片暂未送出，请在话题里重新投递"
        return msg

    # -- 记忆的「不对」 (data contract v34) ------------------------------------------------------------------------------------

    def memory_undo(self, state, chat, row, payload) -> str:
        """不对 on a "记下了" line of a turn on the page: what the line's 不对 on its answer card does (app/memory_collect.py
        take_back, the card's lines redrawn); a line taken back already says so, done."""
        topic = str(row.get("topic_key") or "")
        job_id, entry_id = str(payload.get("job_id") or "").strip(), str(payload.get("entry_id") or "").strip()
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not job_id.isdigit() or not entry_id:
            raise ValueError("没有任务编号或记忆编号")
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能撤销记忆")
        app, ctx = self.topic(state, chat, topic)
        record = next((each for each in topic_job_records(state, topic, chat_id=chat) if str(each.get("job_id")) == job_id), None)
        if record is None:
            raise ValueError(f"这个话题里没有任务 #{job_id}")
        note = next((each for each in record.get("memory_notes") or () if isinstance(each, dict) and each.get("entry_id") == entry_id), None)
        if note is None:
            raise ValueError("这一轮没有记下这条记忆")
        notes = memory_collect.take_back(state, topic, record, entry_id)
        if notes is None:
            return "这条记忆已经撤销过了"
        try:
            memory_collect.show(ctx, app.controls.messenger, record, notes, self.runtime.log)
        except Exception as exc:  # noqa: BLE001 - taken back all the same; the card's lines follow on its next redraw
            self.runtime.log(f"web memory_undo card not redrawn: {type(exc).__name__}")
        return "已撤销：" + " ".join(str(note.get("text") or "").split())[:40]

    # -- 定时回看的「取消」 (data contract v35) ------------------------------------------------------------------------------

    def revisit_cancel(self, state, chat, row, payload) -> str:
        """取消 on a topic's 定时回看 (the 看板's 取消, core/revisits.py cancel): the record asked for at ``payload.set_at`` is removed, a newer one
        stays. Done when it is gone already (taken back or run); ValueError, nothing removed, when Covey is looking at it now (FIRED) or
        a newer one replaced it. The owner's, on a topic of his private chat. The collector looks at the topic at once (web_sync.py)."""
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        set_at = payload.get("set_at")
        if isinstance(set_at, bool) or not isinstance(set_at, (int, float)) or set_at != set_at or set_at <= 0:
            raise ValueError("没有预约时刻 set_at")
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能取消定时回看")
        self.topic(state, chat, topic)
        found = revisits.read(state, topic) if revisits.enabled() else {}
        if not found or found.get("chat_id") != chat:
            return "这条定时回看已经没有了（已经回看过，或已取消）"
        if abs(float(found.get("set_at") or 0) - float(set_at)) >= 0.001:
            raise ValueError("这条定时回看已经换成了新的，没有取消，请看页面上最新的")
        if found.get("state") == revisits.FIRED:
            raise ValueError("Covey 已经在回看了，这一次取消不了")
        if not revisits.cancel(state, topic, set_at):
            return "这条定时回看已经没有了（已经回看过，或已取消）"
        self.runtime.log(f"revisit cancelled from the page topic={topic[-8:]}")
        return "已取消定时回看"

    def revisit_now(self, state, chat, row, payload) -> str:
        """立即看 on a topic's 定时回看 (app/revisits.py trigger_now): pulls a matching PENDING record's ``due_at``
        forward to now and wakes the revisits thread. Guarded by ``payload.set_at`` and owner-only access."""
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        set_at = payload.get("set_at")
        if isinstance(set_at, bool) or not isinstance(set_at, (int, float)) or set_at != set_at or set_at <= 0:
            raise ValueError("没有预约时刻 set_at")
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有主人能触发立即回看")
        self.topic(state, chat, topic)
        found = revisits.read(state, topic) if revisits.enabled() else {}
        if not found or found.get("chat_id") != chat:
            raise ValueError("这条定时回看已经没有了（已经回看过，或已取消）")
        if abs(float(found.get("set_at") or 0) - float(set_at)) >= 0.001:
            raise ValueError("这条定时回看已经换成了新的，没有触发，请看页面上最新的")
        if found.get("state") == revisits.FIRED:
            return "Covey 已经在回看了"
        if not revisit_rules.trigger_now(state, topic, set_at, revisits=getattr(self.env, "revisits", None)):
            raise ValueError("这条定时回看状态已变化，请刷新查看最新状态")
        if self.on_touch is not None:
            self.on_touch(topic)
        self.runtime.log(f"revisit triggered now from the page topic={topic[-8:]}")
        return "已安排立即回看"

    def reopen(self, state, chat, row, payload) -> str:
        record = self.owned_project(state, chat, row, "重开")
        self.check_delegation(record)
        pid = str(record["id"])
        if record.get("state") == projects.CANCELLED:
            raise ValueError("这个专项已经取消，不能重开")
        if record.get("state") == projects.ACTIVE:
            return "这个专项已经在做了"
        if record.get("state") == projects.DONE:
            projects.update(state, pid, project_loop.owner_spoke)
            return "已重新打开，负责人等你的新要求"
        if record.get("state_reason") not in projects.RESUMABLE:
            raise ValueError("这个专项现在的停住原因不能由网页重开，请在飞书里处理")
        projects.update(state, pid, project_loop.reopen)
        return "已重新展开"

    # -- 本地文件预览、本机打开与历史消息回退重跑 (app/web_local_ops.py) ------------------------------------------------------

    _resolve_local_path = staticmethod(web_local_ops.resolve_local_path)

    def file_preview(self, state, chat, row, payload) -> str:
        return web_local_ops.file_preview(self, payload)

    def file_open(self, state, chat, row, payload) -> str:
        return web_local_ops.file_open(self, payload)

    def semantic_search(self, state, chat, row, payload) -> str:
        return web_semantic_search.semantic_search(self, state, chat, payload)

    def edit_resend(self, state, chat, row, payload) -> str:
        return web_local_ops.edit_resend(self, state, chat, row, payload)

    def stuck_look(self, state, chat, row, payload) -> str:
        """Read-only diagnostic look for web UI (W50 Batch 2 / Batch 6): returns JSON string of ``diagnostic_view`` for
        one running topic when ``topic_key`` is given, or ``running_diagnostics`` overview when omitted.
        Never stops, kills or mutates any task."""
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有机器人的使用者能查看运行诊断")
        topic = str(row.get("topic_key") or "").strip()
        if not topic:
            data = stuck_check.running_diagnostics(state, chat_id=chat)
            return json.dumps(data, ensure_ascii=False)
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not is_butler_root(topic, chat):
            is_lead = (bool(projects.lead_record(state, topic, chat))
                       or any(str(rec.get("lead_topic_id") or "") == topic for rec in projects.records(state, chat)))
            if not is_lead:
                data = read_object(topic_file(state, topic))
                if not data or data.get("chat_id") != chat:
                    raise ValueError("这个话题不认识，或不在你的私聊里")
                if data.get("proxy"):
                    raise ValueError("代答的话题不在网页上")
        if is_butler_root(topic, chat):
            records = [
                rec for member in self._butler_family(topic, chat)
                for rec in topic_job_records(state, member, chat_id=chat)
            ]
            records.sort(key=board_read.job_number)
        else:
            records = topic_job_records(state, topic, chat_id=chat)
        want_job = payload.get("job_id")
        if want_job is not None and str(want_job).strip():
            record = next((each for each in reversed(records) if str(each.get("job_id") or "") == str(want_job).strip()), None)
        else:
            record = next((each for each in reversed(records) if each.get("status") in RUNNING), None)
        if record is None:
            raise ValueError("当前话题没有正在运行的任务")
        if record.get("status") not in RUNNING:
            ended = {
                "mode": "topic",
                "topic_key": topic,
                "job_id": record.get("job_id"),
                "status": str(record.get("status") or ""),
                "ended": True,
                "verdict": f"任务 #{record.get('job_id')} 已经结束了，不用再看。",
                "lines": [],
                "checked_at": int(time.time()),
            }
            return json.dumps(ended, ensure_ascii=False)
        found = stuck_check.facts(state, record)
        view = stuck_check.diagnostic_view(found, job_id=record.get("job_id"), status=record.get("status"), topic_key=topic)
        return json.dumps(view, ensure_ascii=False)

    # -- 话题内 @模型 子 Agent (app/invited_subagents.py) 与多模型讨论 (app/model_council.py) ------------------------------------

    def say_model_subagents(self, state, chat, row, payload, text, files) -> str:
        from covey.app import invited_subagents, model_council
        topic = str(row.get("topic_key") or "")
        if not topic or is_butler_root(topic, chat):
            raise ValueError("请在具体话题里通过 @ 邀请模型子 Agent")
        lead = projects.lead_record(state, topic, chat)
        if lead:
            app = self.lead_app(state, lead)
            if lead.get("state") == projects.DONE:
                projects.update(state, lead["id"], project_loop.owner_spoke)
            topic_title = str(lead.get("name") or lead.get("title") or "专项负责人")
            workdir = app.harness.context.default_workdir
        else:
            app, ctx = self.topic(state, chat, topic)
            meta = read_object(topic_file(state, topic))
            topic_title = str(meta.get("title") or "")
            raw_dir = str(meta.get("workdir") or getattr(ctx, "workdir", "") or "").strip()
            workdir = Path(raw_dir) if raw_dir else ctx.default_workdir
        full_text = self.attach(state, topic, text, files)
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        return invited_subagents.start_model_subagents(
            self.env,
            app,
            state,
            chat,
            topic,
            str(row.get("op_id") or ""),
            full_text,
            list(payload.get("models") or ()),
            ask_model=model_council.ask_council_model,
            topic_title=topic_title,
            workdir=workdir,
            on_update=touch,
        )

    def council(self, state, chat, row, payload) -> str:
        from covey.app import model_council
        topic = str(row.get("topic_key") or "")
        if not topic or is_butler_root(topic, chat):
            raise ValueError("多模型讨论需要在具体话题里发起")
        lead = projects.lead_record(state, topic, chat)
        if lead:
            app = self.lead_app(state, lead)
            topic_title = str(lead.get("name") or lead.get("title") or "专项负责人")
            workdir = None
        else:
            app, ctx = self.topic(state, chat, topic)
            meta = read_object(topic_file(state, topic))
            topic_title = str(meta.get("title") or "")
            raw_dir = str(meta.get("workdir") or getattr(ctx, "workdir", "") or "").strip()
            workdir = Path(raw_dir) if raw_dir else None
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        return model_council.start_council(
            self.env,
            app,
            state,
            chat,
            topic,
            str(row.get("op_id") or ""),
            payload,
            topic_title=topic_title,
            workdir=workdir,
            on_update=touch,
        )

    def council_say(self, state, chat, row, payload) -> str:
        from covey.app import model_council
        topic = str(row.get("topic_key") or "")
        if not topic or is_butler_root(topic, chat):
            raise ValueError("请在具体话题里参与多模型讨论")
        lead = projects.lead_record(state, topic, chat)
        if lead:
            app = self.lead_app(state, lead)
            topic_title = str(lead.get("name") or lead.get("title") or "专项负责人")
            workdir = None
        else:
            app, ctx = self.topic(state, chat, topic)
            meta = read_object(topic_file(state, topic))
            topic_title = str(meta.get("title") or "")
            raw_dir = str(meta.get("workdir") or getattr(ctx, "workdir", "") or "").strip()
            workdir = Path(raw_dir) if raw_dir else None
        cid = str(payload.get("council_id") or "")
        text = str(payload.get("text") or "").strip()
        raw_targets = payload.get("target_keys")
        targets = [str(k).strip() for k in raw_targets if isinstance(k, str) and str(k).strip()] if isinstance(raw_targets, list) else None
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        return model_council.interject_council(
            self.env,
            app,
            state,
            chat,
            topic,
            cid,
            text,
            target_keys=targets,
            message_id=f"web-{row.get('op_id') or ''}",
            topic_title=topic_title,
            workdir=workdir,
            on_update=touch,
        )

    def council_decide(self, state, chat, row, payload) -> str:
        from covey.app import model_council
        topic = str(row.get("topic_key") or "")
        if not topic or is_butler_root(topic, chat):
            raise ValueError("请在具体话题里发起讨论决断")
        lead = projects.lead_record(state, topic, chat)
        if lead:
            from covey.app import binding
            if not any(self.runtime.jobs.topic_jobs(topic, chat)):
                binding.consume_pending_lead_switch(self.env, state, topic, chat)
        app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
        cid = str(payload.get("council_id") or "")
        note = str(payload.get("text") or "").strip()
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        return model_council.decide_council(
            self.env,
            app,
            state,
            chat,
            topic,
            cid,
            owner_note=note,
            message_id=f"web-{row.get('op_id') or ''}",
            on_update=touch,
        )

    def council_stop(self, state, chat, row, payload) -> str:
        from covey.app import model_council
        topic = str(row.get("topic_key") or "")
        if not topic:
            raise ValueError("缺少 topic_key")
        lead = projects.lead_record(state, topic, chat)
        if lead:
            ctx = getattr(getattr(self.lead_app(state, lead), "harness", None), "context", None)
        else:
            _, ctx = self.topic(state, chat, topic)
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        cid = str(payload.get("council_id") or "")
        if cid.startswith("at-"):
            from covey.app import invited_subagents
            return invited_subagents.stop_subagent(state, topic, cid, on_update=touch)
        return model_council.stop_council(state, topic, cid, env=self.env, ctx=ctx, on_update=touch)

    # -- 可编辑待发队列 (core/queued_inputs.py) --------------------------------------------------------------------------------

    def queue_edit(self, state, chat, row, payload) -> str:
        topic = str(row.get("topic_key") or "")
        item_id = str(payload.get("item_id") or "").strip()
        text = str(payload.get("text") or "").strip()
        if not topic or not item_id:
            raise ValueError("缺少话题或队列编号")
        if not text:
            raise ValueError("修改后的内容不能为空")
        if len(text) > SAY_CHARS:
            raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
        if not projects.lead_record(state, topic, chat):
            self.topic(state, chat, topic)
        if queued_inputs.update_item(state, topic, item_id, text) is None:
            raise ValueError("这条排队消息已经发出或被移出了")
        if self.on_touch is not None:
            self.on_touch(topic)
        return "已更新排队消息"

    def queue_remove(self, state, chat, row, payload) -> str:
        topic = str(row.get("topic_key") or "")
        item_id = str(payload.get("item_id") or "").strip()
        if not topic or not item_id:
            raise ValueError("缺少话题或队列编号")
        if not projects.lead_record(state, topic, chat):
            self.topic(state, chat, topic)
        removed = queued_inputs.remove_item(state, topic, item_id)
        if self.on_touch is not None:
            self.on_touch(topic)
        return "已移出待发队列" if removed is not None else "这条排队消息已经不在队列里了"

    @staticmethod
    def subagents_hold(topic) -> bool:
        """Whether ``topic``'s @-model subagents hold what the owner queues (app/invited_subagents.py holds_queue)."""
        from covey.app import invited_subagents

        return invited_subagents.holds_queue(topic)

    def queue_steer(self, state, chat, row, payload) -> str:
        topic = str(row.get("topic_key") or "")
        item_id = str(payload.get("item_id") or "").strip()
        if not topic or not item_id:
            raise ValueError("缺少话题或队列编号")
        if not projects.lead_record(state, topic, chat):
            self.topic(state, chat, topic)
        message_id = PREFIX + str(row.get("op_id"))
        item = queued_inputs.claim_item(state, topic, item_id, message_id=message_id, mode="steer")
        if item is None:
            raise ValueError("这条排队消息已经发出、正在发送或被移出了")
        try:
            # 立即发送: now, beside @-model subagents that run (say would queue it again behind their handover).
            result = self.say(state, chat, row, {"text": item["text"], "now": True})
        except Exception:
            # Not said (unless already registered): release claim so original text stays where it was.
            if any(str(getattr(j, "message_id", "") or "") == message_id for j in self.runtime.jobs.topic_jobs(topic, chat)):
                queued_inputs.complete_claim(state, topic, item_id, message_id=message_id)
            else:
                queued_inputs.release_claim(state, topic, item_id)
            if self.on_touch is not None:
                self.on_touch(topic)
            raise
        queued_inputs.complete_claim(state, topic, item_id, message_id=message_id)
        if self.on_touch is not None:
            self.on_touch(topic)
        return result

    def drain_queued_inputs(self, state: Path, chat: str) -> list[str]:
        """Claim and submit the head queued input for any topic whose previous turn ended normally and is not
        explicitly ended (web_ended.holds). The item stays on disk marked dispatching until its job is recoverable;
        one that makes no task has its claim released with its failure counted and is tried again after a wait
        (queued_inputs.RETRY_SECONDS); after queued_inputs.MAX_ATTEMPTS, or once the submission refused it outright,
        the topic waits for the owner."""
        import os
        from covey.core import model_council as core_council, web_ended
        from covey.core.history_storage import recent_history
        from covey.core.statuses import RUNNING
        drained: list[str] = []
        queued_inputs.reconcile_dispatching(
            state,
            current_pid=os.getpid(),
            live_keys=getattr(self.runtime, "adopted_keys", ()) or (),
            log=self.runtime.log,
        )
        for topic in queued_inputs.topics_with_queue(state):
            if is_butler_root(topic, chat):
                continue
            if self.subagents_hold(topic):
                continue  # Its @-model subagents run or have not handed over yet: the queue goes after their handover.
            if core_council.topic_council_running(state, topic):
                continue  # Hold queued inputs while a multi-model council is actively running or synthesizing.
            with resource_lock("web-ended-topic", f"{Path(state).resolve()}:{chat}:{topic}"):
                topic_jobs = self.runtime.jobs.topic_jobs(topic, chat)
                if any(job_stage(j) != "ended" for j in topic_jobs):
                    continue
                if self.asking(state, chat, topic):
                    continue
                records = sorted(topic_job_records(state, topic, chat_id=chat), key=lambda r: int(r.get("job_id") or 0))
                latest = records[-1] if records else None
                if latest is not None:
                    st = str(latest.get("status") or "")
                    if st in RUNNING or st == "waiting_user":
                        continue
                    if st == "cancelled" and str(latest.get("cancel_requested_by") or "") in look.OWNER_STOPS:
                        continue
                if web_ended.holds(web_ended.entry(state, chat, topic), latest):
                    continue
                # Claimed in-place under the queue's lock, so 立即发送 and this never both send it, and a sudden
                # process exit leaves the original text on disk with its message_id for startup reconciliation.
                item = queued_inputs.claim_head(
                    state,
                    topic,
                    message_id_fn=lambda row: PREFIX + str(row["id"]),
                    mode="drain",
                    skip_stuck=True,
                )
            if not item:
                continue
            message = PREFIX + str(item["id"])
            error, refused = "", False
            try:
                if any(str(r.get("message_id") or "") == message for r in records):
                    queued_inputs.complete_claim(state, topic, item["id"], message_id=message)
                    continue  # Its task was made before (a removal that failed): never sent twice.
                lead = projects.lead_record(state, topic, chat)
                app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
                owner = self.runtime.owner_open_id or ""
                remember_topic_message(state, topic, chat, message)
                where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
                if where.topic_id != topic:
                    error = "话题对不上"
                else:
                    text = str(item["text"])
                    # A try before may have written its row and then failed to make the task: one row, not two.
                    if not any(str(h.get("message_id") or "") == message for h in recent_history(where.history_path, limit=40)):
                        append_history(where.history_path, "user", text, {"message_id": message, "chat_id": chat, **({"sender_id": owner} if owner else {})})
                    if app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner) is None:
                        # Refused outright, and the submission has told the owner why: not tried again by itself.
                        error, refused = "排不上这一轮", True
            except Exception as exc:  # noqa: BLE001 - isolate per-topic drain errors
                error = type(exc).__name__
                # Raised after the task was registered: it was made, so complete the claim.
                if any(str(getattr(j, "message_id", "") or "") == message for j in self.runtime.jobs.topic_jobs(topic, chat)):
                    error = ""
            if not error:
                queued_inputs.complete_claim(state, topic, item["id"], message_id=message)
                drained.append(topic)
                continue
            try:
                back = queued_inputs.release_claim(state, topic, item["id"], error=error, final=refused)
            except Exception as exc:  # noqa: BLE001 - the item stays on disk, never silently dropped
                self.runtime.log(f"queued input drain topic={topic[:12]} item={item['id']} release failed: {error}; {type(exc).__name__}")
                continue
            attempts = queued_inputs.attempts_of(back or item)
            gave_up = "; auto-drain paused for it" if queued_inputs.stuck(back) else ""
            self.runtime.log(f"queued input drain topic={topic[:12]} item={item['id']} failed ({attempts}/{queued_inputs.MAX_ATTEMPTS}): {error}{gave_up}")
        for kept in queued_inputs.take_corrupt():
            self.runtime.log(f"queued inputs file unreadable, set aside as {kept.name} (topic={kept.parent.name[:12]})")
        return drained
