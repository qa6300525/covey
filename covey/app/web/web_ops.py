"""网页上发来的操作怎么执行 (docs/web.md, COVEY_WEB=1): ``Ops.run`` does one operation of the page's outbox (core/web_sync.py
KINDS) as the owner's own and says (state, message) for the ack.

- ``say``: the words are the owner's, in the topic: a running task takes them as a supplement (app/steer/steering.py deliver_steer, as
  app/butler/butler.py supplement does), else they are queued as the topic's next turn (app/project/triage.py ``correct`` does the same: alias the message
  ``web-<op_id>`` to the topic, event_context, append_history, enqueue_chat_job). A turn the topic's model settings refuse
  (app/submission.py precheck) fails before anything is written or done for it, saying why; nothing of it is said in Feishu. To a topic that waits for the owner's answer the words
  are taken as a message in its thread is in Feishu (app/clicks/interaction.py _interactive_command): with one question waiting they are its
  answer, written (``answer_0``, through the question's own submit path); with several waiting, or one the project's lead holds, they are
  refused, to be answered on the question, and the question is never closed by them (a 补充说明 alone, the page's handiest box,
  would close the question). To the butler's key (core/butler.py butler_topic_id) the words are a message the owner wrote at the top level of
  the private chat: ``hear`` (app/unified.py web_message) takes it through the entry of a Feishu message, access, the duplicate check,
  the extensions and the butler, so the butler answers, opens a topic or hands on as ever. The message id ``web-<op_id>`` is no Feishu
  message: nothing quotes it, replies in its thread or reacts on it (core/topics.py context_for_topic gives the turn no reply target,
  core/placement.py quiet and ``marked``); the butler's words are new top-level messages.
  To a project's lead (core/projects.py lead_record; COVEY_PROJECTS=1) the words are the owner's quoted reply to the project card: the lead's
  topic is spoken to as any (a running turn takes them as a supplement), the project's own word wake-ups aside; a finished project opens
  again with his words (project_loop.owner_spoke), a cancelled one (不要专项, a downgrade, a merge) or a lead that cannot be read is
  ``failed``; never the butler's. In the room, one picked alone with no integrator or quote of a collaboration is whom the words go to,
  whatever the topic_key (``aimed``, core/collab.py route rule 5: a plain quote does not move them).
- ``forget``: one entry of a project's memory is voided as 删 on the project card does it (core/project_memory.py delete); ``done`` says 已作废 with
  the start of its text, an entry that is not there is ``failed``.
- ``seen``: the topic's latest result is marked as seen, as the owner's read receipt in Feishu does (core/topic_seen.py record_reads), so
  the board, the Pins and 手上的事 and the next push (``unseen`` false) follow. Asked again it says done and writes nothing.
- ``topic_rename`` (v60): the owner names one of his topics (core/topics.py set_topic_title; "" gives it back its own title);
  the topic item's ``title`` and ``title_custom`` go up with the ack (app/web/web_sync.py PATCHES).
- ``topic_pin`` (v59): the owner pins (``pinned`` true) or unpins one of his topics on the page's sidebar (core/topic_pins.py; ``at``
  puts back where an unpin took it from); the topic item's ``pinned_at`` goes up with the ack (app/web/web_sync.py PATCHES).
- ``topic_fetch`` (v68): one of the owner's topics older than TOPIC_DAYS the page found in its 历史话题目录 comes back to the page
  (core/web_sync.py fetch: kept there FETCH_DAYS as a pinned one is); the touch builds and pushes it at once.
- ``answer``: the question's own submit path (app/questions/questions.py submit_answer) with the fields of app/answers.py answer_fields as the owner's
  own answer (``owner``: a question without options takes the text written, ``{"skip": true}`` is 不回答此题, and with ``note`` a question
  left out is 不回答此题, as 提交回答 has it since v29). ``skip`` true, and ``ask`` true from a page before v29: the ``note`` alone, which it
  requires. 不处理 beside 提交回答 (cards/question_cards.py aside_offered) by its own path (app/questions/questions.py): ``aside`` true, and
  ``restore`` true is its 撤销. ``files`` and ``reuse_images`` (v100) are taken as a say's (``attach``) into the answer's
  ``_attachments`` (app/answers.py ATTACHMENTS), and with them alone one question is answered by their line, or the
  ``skip``/``delegate`` note is; any not taken fails the whole answer. A question that no longer waits (``settled``):
  the same answer it has is ``done`` and sent nothing; any other is ``failed`` saying who closed it and how (you, the lead, a newer
  question, maintenance, a stop or a switch) and what to do now.
- ``stop``: the topic's task stops as a click on its card's 停止 does: forwarded to its task runner when it has one (app/runner_ipc.py), else
  stopped here (app/clicks/task_controls.py cancel_reply_job_from_card), as app/butler/butler_tracks.py Tracks.stop does. A question the topic waits on is
  closed too, as a project's lead stops a member topic (app/binding.py retire_open_questions: cancelled with the reason ``web_stop``, the
  turn waiting on it cancelled), and what would wake it later is taken back (app/project/project_tools.py put_off: its automatic retries
  waiting, its 到点回来看), as the butler's topic_stop does; a topic with none of these is ``failed``.
- ``reopen``: a project that is folded away or paused opens again by the path the owner's own turn takes (app/project/project_loop.py reopen).
- ``settings``: one change on the page's 设置 (app/web/web_settings.py ``change``: a row of 新话题 or 管家, 记住的工作区's 移除, a workspace's
  用途, a group's 停用 / 启用) through the 设置 card's own code, the owner only (app/access.py ``is_owner``); ``done`` says the
  card's receipt (已保存：之后新开的话题照这个来。), a row the page may not change (私聊顶层的消息, 免@, ...) is ``failed``.
- ``launch``: a new topic with the page's choices, started at once (app/web/web_launch.py): its topic card at the top level of the
  private chat, its first turn the owner's words; a worktree's gets the launch card prefilled.
- ``switch``: the topic's configuration changed as 🔁 换配置's 确认更换 changes it (app/web/web_switch.py, data contract v21); its thread in Feishu
  says so too. Refused while a task of it is queued or runs, for nothing changed, and for a worktree that would have to be made now.
- ``say`` with ``files`` (data contract v21): the owner's attachments, uploaded to the page, are taken from it (app/web/web_files.py, ``fetch``:
  the page's client) into the topic's incoming_media and listed after the words as a Feishu message's are; one that cannot be taken fails the say.
- ``dismiss``: 不管了, the topic taken off the board as the 看板 card's 不管了 does (app/panels/pins.py dismiss); without the board ``failed``.
- ``tidy_decide``: 好 (``choice`` ok) or 不用 (decline) on the 整理专项 panel's suggestion ``proposal`` (data contract v16), through its
  card's own click (app/project/project_tidy.py web_decide); done says what came of it, failed why nothing was done (decided already, ...).
- ``tidy``: 整理专项 (app/project/project_tidy.py start, COVEY_PROJECT_TIDY on): ``scope`` "" for everything, a project id or a word; ``done`` says
  已开始整理，结果发到私聊 (the 整理专项 card goes to the private chat), or 正在整理（12/40） while one runs; off, or too few topics, is ``failed``.
- ``say`` with ``to``, ``integrator`` or ``quote`` (data contract v31, COVEY_COLLAB=1, docs/web.md 协作与三层记忆): without ``to`` of two or
  more and without ``quote.collab`` the words go as above, to the row's topic. With them core/collab.py ``route`` says who owns the
  delivery: the butler or the one picked as before; the butler once, told whom he must find the owner among (the lead alone); a
  collaboration started through ``Collaboration.start`` (``env.collab``: the integrator asks each helper, the owner's words are its
  root ``web-<op_id>``); a quote of a collaboration asks each one picked again (``clarify``), or, none picked, goes to its integrator's
  topic. Off, or without the part, they are ``failed`` (协作没开); the single-target say is the same either way.
- ``stop`` with ``collab``: only that collaboration is stopped (``Collaboration.stop``), the integrator's own task and every helper's work
  stay; off it is ``failed``, never a plain stop of the integrator's task.
- ``recover`` (data contract v33): a button of a turn that did not succeed, ``job_id`` its task, done as the task card's button does it
  (``recover``): 检查并继续 redelivers a saved result or question when the record says so, never running the model again for it.
- ``login`` (self-hosted page, docs/web.md 网页登录确认): a browser asks to sign in, payload ``{request_id, code, browser, os, at}``; the 网页登录确认
  card goes to the private chat (app/web/web_login.py) and the owner's 允许 / 不是我 is told to the page as a ``login`` item; ``done`` says the card was sent
  (not that the owner agreed), a request over 5 minutes old or without the part is ``failed``.
- ``project_stop``, ``project_finish`` (data contract v34): 停止 as the 专项卡's 停止专项 (or the pause card's 停) does it, the tasks of the
  lead and the member topics asked to stop; 收尾 as the pause card's 收尾, or the owner's choice the lead finishes from, the lead's own gates
  (a member topic running or waiting, the 目标检查表) checked first and their reason said, nothing done.
- ``memory_undo`` (data contract v34): 不对 on a turn's "记下了" line as on its answer card (app/memory/memory_collect.py take_back); a line taken
  back already says so, ``done``.
- ``memory_edit`` with ``v: 43`` (the page's 记忆, the owner's only): add, edit, move, archive, restore, void, accept, reject,
  accept_all, reject_all, keep_left, keep_right, keep_both, promote, undo and batch (the 记忆画布's changes at once) of the one store (app/web/web_memory.py edit_v43; import
  and ignore are gone since v45), the operation's id the change's ``undo_token``; an AGENTS.md 建议's accept (v53) gets the
  home (app/web/web_settings.py home_of) and the owner's click as its proof, and a write of AGENTS.md builds the home block again.
  v31's ``memory_fix`` and v37's ``memory_edit`` without ``v`` are gone (T908 M3b): an older page's is refused as an operation
  not known.
- ``revisit_cancel`` (data contract v35): 取消 on a topic's 定时回看, ``payload.set_at`` the time it was asked for (core/revisits.py cancel);
  gone already says so, ``done``; one Covey is looking at now, or a newer one that replaced it, is ``failed`` and stays.
- ``schedule_save``, ``schedule_remove`` (data contract v48, the owner's only): a 周期任务 set, changed, turned off or on, or removed
  (app/panels/schedules.py save and remove, as the butler's schedule_set does them); no topic or project with them.
- ``im_assist`` (data contract v93, the owner's only): the chat area's AI summary or reply draft from the messages the page sends
  (app/web/web_im_assist.py), read-only, no topic or project; the answer rides the ack's data.
The topic or project has to be the owner's private chat's, known and not over; anything else is ``failed`` with the reason. A topic of
a group the page shows (data contract v61, app/web/web_sync.py group_scope) is the one exception: every operation on it runs in its
group (``chat_for``), as the owner's click or message there would (stop and answer update the group's cards, a say is the group topic's
next turn or supplement, its card saying 主人在网页工作台说); 不管了 is kept in the group's own record (core/spaces.py note_group).

Rules (AGENTS.md): nothing is sent from under a record's lock; a write to a task is not replayed (the ledger, core/web_sync.py, keeps an
operation from running twice); a task process is not touched except through the click it already takes."""
from __future__ import annotations

import dataclasses
import json
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote

from covey.app.turns import auto_retry, detached, live, policy_retry, reply_docs, stuck_check, worker_failover
from covey.app.project import project_clicks, project_context, project_lead, project_loop, project_members, project_tools
from covey.app.memory import memory_collect, memory_proof
from covey.app.answers import (ATTACHMENTS, WEB, AnswerBy, AnswerIncomplete, answer_fields, delegate_fields, skip_all_fields,
                               submitted_answer)
from covey.app.binding import stale_job_card
from covey.app.card_lanes import after_ack
from covey.app.runtime import job_stage, supplement_target_of
from covey.app.submission import HarnessChanged
from covey.app.topics import RetiredHarness
from covey.app.panels import bg_commands, quota_watch, schedules, self_upgrade
from covey.app import artifact_policy
from covey.app.web import (web_artifacts, web_files, web_im_assist, web_memory, web_plugin_images, web_plugins, web_quota,
                           web_turns)
from covey.app.web.web_settings import WebSettings
from covey.app.web.web_turns import BACKUP, STOP_AUTO_RETRY
from covey.core import agent_command, bg, board_read, by_line, inbound_ledger, collab, collab_records, failure, home_files, memstore, notes, project_memory, projects, revisits, triage, turn_source, web_sync
from covey.core import avatars, night_auto_advance, spaces, timing, topic_pins
from covey.core import worker_failover as pool_rules
from covey.core.attachments import message_words, parse_attachment_block, split_message_words
from covey.core.butler import butler_topic_id, is_butler_root, is_butler_root_or_track
from covey.core.history_storage import append_history, update_history_message
from covey.core.jobs import JOB_STOP_ACTION_KIND, find_job_record, topic_job_records, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.scheduler import is_answer_continuation
from covey.core.state import read_for_write, read_object, write_json
from covey.core.statuses import NOT_ENDED, RUNNING
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import TITLE_CHARS, remember_topic_message, set_topic_title, topic_file, topic_title
from covey.core.trace_store import load_trace, trace_path
from covey.cards.question_cards import SET_ASIDE, SUPPLEMENT
from covey.feishu import docs as feishu_docs
from covey.feishu.drive import DriveError
from covey.feishu.events import REPLY_CONTEXT

DONE, FAILED = "done", "failed"
SAY_CHARS = 20000
WEB_STOP_NOTE = "你在网页上停了这个话题"
# A note_op that writes to the note of a project that has ended (``_note_target``): its doc is still the owner's in
# Feishu, so the page can open it there.
ENDED_NOTE = "这个专项已经结束，它的笔记现在只能查看；要改请直接到飞书文档里改"
GROUP_STOP_NOTE = "在网页上停了这个话题"  # The same in a group's topic (data contract v61): the group reads the cards, not the owner; who and when follow it (``stop_note``).


def stop_note(state_dir, chat, private) -> str:
    """What the page's stop says on a card: 你在网页上停了这个话题 in the owner's private chat, in a group's topic who stopped it
    and when after it ("在网页上停了这个话题：李四 · 14:05", core/by_line.py: the owner's name as the Bridge has it)."""
    if private:
        return WEB_STOP_NOTE
    return f"{GROUP_STOP_NOTE}：{by_line.text(by_line.person(state_dir, chat), time.time())}"


def _stamp_job_source_op(state: Path, job_key: str, op_id: str, *, supplement: bool = False) -> None:
    """Record the originating web ``op_id`` on an existing job record for exact echo reconciliation."""
    clean_key, clean_op = str(job_key or "").strip(), str(op_id or "").strip()
    if not clean_key or not clean_op:
        return
    existing = find_job_record(state, clean_key)
    if existing is None:
        return
    if supplement:
        raw_ops = existing.get("source_ops")
        ops = [item for item in raw_ops if isinstance(item, str) and item] if isinstance(raw_ops, list) else []
        if clean_op not in ops:
            ops = (ops + [clean_op])[-32:]
        upsert_job_record(state, clean_key, source_ops=ops, last_source_op=clean_op)
        return
    upsert_job_record(state, clean_key, source_op=clean_op)


def _target_job_id(payload) -> int | None:
    """Optional running target job id from the page; None when omitted so older pages stay compatible."""
    raw = payload.get("target_job_id")
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if not text.isdigit() or int(text) <= 0:
        raise ValueError("目标任务编号不合法")
    return int(text)
PREFIX = web_sync.PREFIX  # The message id of the owner's words from the page: ``web-<op_id>``.
TOPIC_ID = re.compile(r"[0-9a-f]{16,128}")
TOKEN = re.compile(r"[0-9A-Za-z_-]{6,128}")
ARTIFACT_KEY = re.compile(r"[0-9a-f]{24}")  # core/checkpoint.py artifact_key.
# ``recover``'s actions (data contract v33): core/failure.py's continue, retry, diagnose and split, and 停止自动重试.
RECOVER_ACTIONS = (failure.CONTINUE, failure.RETRY, failure.DIAGNOSE, failure.SPLIT, STOP_AUTO_RETRY, BACKUP)
# The message id of the turn a ``recover`` starts: ``recover-<op_id>``, as a card click's is its event id. Not ``web-``: those are the
# owner's own words (app/project/project_lead.py OWNER_PREFIXES, app/butler/butler_asks.py, app/collab/collab_flow.py), and a retry or a 看原因 says none.
RECOVER_PREFIX = "recover-"
# 收尾 from the page on a project that is on (no pause put to the owner): the lead's ``owner_choice`` receipt, as the pause card's.
WEB_FINISH = ("用户在网页上选了收尾：这个专项不再开新的话题。请总结做完了什么、还有什么没做完，用 project_note 标 report 告诉用户，"
              "然后调 project_finish（还有话题在做时它会拒绝，等它们结束再收尾）。")
RECOVER_DONE = {failure.DIAGNOSE: "已开始只读排查，定位失败原因（不修改文件、不重跑任务）",
                failure.SPLIT: "已开始拆小步骤重试"}


def check_upgrade(upgrader, checked=None) -> None:
    """``upgrade`` check's worker: delegates to ``upgrader.check`` (never clearing another in-flight check's
    ``checking`` state) and notifies ``checked()`` once done. Never raises."""
    try:
        upgrader.check()
    except Exception as exc:  # noqa: BLE001 - the item says what the last check found
        upgrader.log(f"web upgrade check failed: {type(exc).__name__}")
    try:
        if checked is not None:
            checked()
    except Exception as exc:  # noqa: BLE001 - the pass pushes it on its next step
        upgrader.log(f"web upgrade check not pushed: {type(exc).__name__}")


class Ops:
    """The page's operations done in this Bridge. ``env``: app/butler/butler_env.py ButlerEnv (runtime, topics, state_dir). ``hear(event)``: takes
    the owner's top-level message ``event`` as the Feishu consumer would give it and answers why it did not take it ('' when it did);
    None: the butler cannot be spoken to from the page."""

    def __init__(self, env, hear=None, fetch=None, login=None, on_touch=None) -> None:
        self.env = env
        self.web_login = login  # app/web/web_login.py WebLogin: the 网页登录确认 card of ``login``; None: ``login`` is refused.
        self.hear = hear
        self.fetch = fetch  # request(method, path) of the page's /openapi (app/web/web_push_client.py Client.request): a say's files; None: none taken.
        self.web_settings = WebSettings(env)  # The 设置 page's snapshot (app/web/web_sync.py) and its changes (``settings``).
        self._web_plugins = None  # app/web/web_plugins.py WebPlugins controller, lazily created on first use.
        self._refresher = None  # web_quota.Refresher of ``quota_refresh``, made on the first one (it needs the state directory).
        self._upgrader = None  # self_upgrade, made once the state directory is known (build_context fills it in before any thread).
        # Called once a check the page asked for (``upgrade`` check) ended in its thread: app/web/web_sync.py pushes what it found.
        self.checked = None
        self.quota_pushed = None  # 刷新's push of the page's item as a side of its reading ends (app/web/web_sync.py sets it).
        self.plugins_changed = None  # Async plugin op finished: app/web/web_sync.py pushes updated plugin:* snapshots.
        self.image_put = None  # A plugin's chat picture to the page (bytes, mime, full=...) -> {"id", "w", "h", "mime"}: app/web/web_sync.py.
        # What a plugin's pictures are on the page (plugin_id, kind, keys) -> {key: {"id", "w", "h"}}, noting them (plugin_id, kind,
        # {key: shown}) and a picture the page no longer has (image_id): app/web/web_sync.py.
        self.image_known = None
        self.image_note = None
        self.image_forget = None
        self.image_put_batch = None  # Batch picture upload (items, thumb_only=...) -> list[dict | None]: app/web/web_sync.py.
        self.image_put_files = None  # Path-cached batch avatar upload (items, thumb_only=...) -> list[dict | None]: app/web/web_sync.py.
        self.file_put = None  # A plugin's chat file to the page (bytes, name, mime) -> {"id", "name", "mime", "size"}: app/web/web_sync.py.
        self.browser = None  # The 网页签 (app/web/web_browser.py WebBrowser): app/web/web_sync.py sets it.
        self.on_touch = on_touch  # Notify WebSync to rebuild/push a topic right away (council, revisit_now).
        # The groups whose topics the page shows now (app/web/web_sync.py group_scope, data contract v61): chat_id -> its view. {}: none,
        # and an operation reads nothing more than it did before.
        self.shown = lambda: {}
        self.groups_changed = lambda: None  # A group's record changed (its 不管了): app/web/web_sync.py reads the groups again.
        self._touched_lock = threading.Lock()
        # op_id -> the project ids an operation changed (topic_move, project_rename, project_avatar, launch, reopen, project_stop,
        # project_finish): their items go up with its ack (K5), so the page does not wait for the next quick look to draw the change.
        self._touched_projects = {}
        self._op_data = {}  # op_id -> ephemeral read-only payload carried on /sync/ack (steps_fetch, share_doc, plugin_op, note_op, artifact_fetch, im_assist).
        self._plugin_push = set()  # op_ids of plugin_op actions that changed state and should K5-refresh plugin:* before ack.
        self._note_patch = {}  # op_id -> (scope, key) of note_op mutations that should K5-refresh topic/project note_meta.
        self.steps_max_bytes = lambda: web_turns.FULL_STEPS_BYTES

    def _note_projects(self, op_id: str, *pids) -> None:
        ids = [str(p) for p in pids if p]
        if not op_id or not ids:
            return
        with self._touched_lock:
            self._touched_projects[op_id] = ids

    def pop_touched_projects(self, op_id: str) -> list:
        with self._touched_lock:
            return self._touched_projects.pop(op_id, [])

    def _set_op_data(self, op_id: str, data: dict) -> None:
        if not op_id:
            return
        with self._touched_lock:
            self._op_data[op_id] = data
            while len(self._op_data) > 128:
                self._op_data.pop(next(iter(self._op_data)))

    def pop_op_data(self, op_id: str):
        with self._touched_lock:
            return self._op_data.pop(op_id, None)

    def _note_plugin_push(self, op_id: str) -> None:
        if not op_id:
            return
        with self._touched_lock:
            self._plugin_push.add(op_id)

    def pop_plugin_push(self, op_id: str) -> bool:
        with self._touched_lock:
            if op_id in self._plugin_push:
                self._plugin_push.remove(op_id)
                return True
            return False

    def _note_patch_target(self, op_id: str, scope: str, key: str) -> None:
        if not op_id or not scope or not key:
            return
        with self._touched_lock:
            self._note_patch[op_id] = (scope, key)
            while len(self._note_patch) > 64:
                self._note_patch.pop(next(iter(self._note_patch)))

    def pop_note_patch(self, op_id: str) -> tuple[str, str] | None:
        with self._touched_lock:
            return self._note_patch.pop(op_id, None)

    @property
    def web_plugins(self) -> web_plugins.WebPlugins:
        """Lazy Plugin Center controller (``app/web/web_plugins.py``) bound to this Bridge."""
        if self._web_plugins is None:
            self._web_plugins = web_plugins.WebPlugins(
                self.env,
                on_changed=lambda: (self.plugins_changed or (lambda: 0))(),
                put_image=self.put_image,
                put_images_batch=self.put_images_batch,
                put_image_files=self.put_image_files,
                fetch_upload=self.fetch,
                put_file=self.put_file,
                plugin_images=web_plugin_images.PluginImages(
                    known=lambda pid, kind, keys: self.image_known(pid, kind, keys) if self.image_known else {},
                    note=lambda pid, kind, shown: self.image_note(pid, kind, shown) if self.image_note else None,
                    forget=lambda ident: bool(self.image_forget and self.image_forget(ident)),
                ),
            )
        return self._web_plugins

    def put_image(self, data: bytes, mime: str, full: bool = True, full_later: bool = False) -> dict:
        if self.image_put is None:
            raise ValueError("网页图片通道还没准备好")
        if full_later:
            return self.image_put(data, mime, full=False, full_later=True)
        return self.image_put(data, mime, full=full)

    def put_images_batch(self, items: list[tuple[bytes, str]], thumb_only: bool = False) -> list[dict | None]:
        if self.image_put_batch is not None:
            return self.image_put_batch(items, thumb_only=thumb_only)
        if self.image_put is None:
            raise ValueError("网页图片通道还没准备好")
        out: list[dict | None] = []
        for data, mime in items:
            try:
                out.append(self.image_put(data, mime))
            except ValueError:
                out.append(None)
        return out

    def put_image_files(self, items, thumb_only: bool = True) -> list[dict | None]:
        if self.image_put_files is not None:
            return self.image_put_files(items, thumb_only=thumb_only)
        loaded: list[tuple[int, bytes, str]] = []
        for idx, (_, _, _, read_fn) in enumerate(items):
            try:
                data, mime = read_fn()
            except ValueError as exc:
                self.runtime.log(f"web image fallback file read refused: {exc}")
                continue
            loaded.append((idx, data, mime))
        results = self.put_images_batch([(d, m) for _, d, m in loaded], thumb_only=thumb_only) if loaded else []
        out: list[dict | None] = [None] * len(items)
        for (idx, _, _), res in zip(loaded, results):
            out[idx] = res
        return out

    def put_file(self, data: bytes, name: str, mime: str) -> dict:
        if self.file_put is None:
            raise ValueError("网页文件通道还没准备好")
        return self.file_put(data, name, mime)

    @property
    def runtime(self):
        return self.env.runtime

    @property
    def self_upgrade(self):
        """版本与更新 (``upgrade``, v39, app/panels/self_upgrade.py): its checks and the upgrade it starts, one for the Bridge (app/web/web_sync.py
        pushes its item and runs its thread); None before the state directory is known."""
        if self._upgrader is None and self.env.state_dir:
            self._upgrader = self_upgrade.shared(self.env.state_dir, self.runtime.log)
        return self._upgrader

    @property
    def quota_refresher(self):
        """账号与额度's 刷新 (``quota_refresh``, v42, app/web/web_quota.py Refresher): one for the Bridge, so its cooldown is one."""
        if self._refresher is None and self.env.state_dir:
            self._refresher = web_quota.Refresher(  # The apps are read when asked: they come after this object.
                self.env.state_dir, log=self.runtime.log,
                command=lambda: web_quota.agy_command(getattr(getattr(self.env, "topics", None), "apps", None)),
                pushed=lambda: (self.quota_pushed or (lambda: 0))(),
                apps=lambda: getattr(getattr(self.env, "topics", None), "apps", None) or {})
        return self._refresher

    def run(self, row) -> tuple:
        """(state, message) of one outbox row; never raises."""
        kind = str(row.get("kind") or "")
        try:
            handler = {"say": self.say, "answer": self.answer, "stop": self.stop, "reopen": self.reopen, "seen": self.seen,
                       "forget": self.forget, "tidy": self.tidy, "settings": self.settings,
                       "dismiss": self.dismiss, "tidy_decide": self.tidy_decide, "launch": self.launch,
                       "switch": self.switch, "recover": self.recover,
                       "login": self.login, "project_finish": self.project_finish, "project_stop": self.project_stop,
                       "memory_undo": self.memory_undo, "revisit_cancel": self.revisit_cancel,
                       "revisit_now": self.revisit_now, "end": self.end,
                       "bg_stop": self.bg_stop,
                       "memory_edit": self.memory_edit, "upgrade": self.upgrade,
                       "quota_refresh": self.quota_refresh, "schedule_save": self.schedule_save,
                       "schedule_remove": self.schedule_remove,
                       "topic_pin": self.topic_pin, "topic_rename": self.topic_rename,
                       "topic_move": self.topic_move, "project_rename": self.project_rename,
                       "project_avatar": self.project_avatar, "project_pin": self.project_pin,
                       "project_lane": self.project_lane, "topic_fetch": self.topic_fetch,
                       "steps_fetch": self.steps_fetch, "share_doc": self.share_doc,
                       "queue_edit": self.queue_edit, "owner_send_act": self.owner_send_act,
                       "plugin_op": self.plugin_op, "note_op": self.note_op,
                       "artifact_fetch": self.artifact_fetch, "im_assist": self.im_assist,
                       "browser_op": self.browser_op, "stuck_look": self.stuck_look,
                       "council": self.council, "council_say": self.council_say,
                       "council_decide": self.council_decide, "council_stop": self.council_stop}.get(kind)
            if handler is None:
                raise ValueError(f"不认识的操作：{kind[:20]}")
            chat = self.runtime.access.owner_space()
            if not chat:
                raise ValueError("Covey 还不知道你的私聊，先在飞书里和机器人说句话"
                                 if self.runtime.access.channel_enabled("feishu")
                                 else "Covey 还没初始化主空间，请先启动服务")
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            chat = self.chat_for(Path(self.env.state_dir), chat, kind, row)
            # A ``timing flow=web_op`` line: where a say's seconds go before its turn is queued (prepare, records, reserve, facts,
            # recorded), as a Feishu message's flow says it.
            with timing.flow("web_op", kind=kind, seq=row.get("seq")):
                return DONE, handler(Path(self.env.state_dir), chat, row, payload) or "已执行"
        except ValueError as exc:
            return FAILED, str(exc)
        except Exception as exc:  # noqa: BLE001 - the page is told, the Bridge goes on
            self.runtime.log(f"web op {kind} failed: {type(exc).__name__}")
            return FAILED, "这次没办成，可以再点一次；还不行就看诊断"

    def chat_for(self, state, chat, kind, row) -> str:
        """The chat the operation ``kind`` on ``row``'s topic runs in: the private chat ``chat``, or the group of a group's topic the page
        shows (data contract v61, ``shown``), where every operation runs as it would on one of the chat's, or, for the few kinds of
        OUTSIDE_TOPIC_OPS (core/web_sync.py), the chat of a 直答话题 opened outside the owner's chats (v95). ``chat`` for a row without a
        topic, a topic of the chat, or one of a group the page does not show (the operation then refuses it as ever). With no group
        shown its topic.json is read here only for those few kinds on a topic the page fetched (or is fetching)."""
        topic = str(row.get("topic_key") or "")
        if kind == "say" and isinstance(row.get("payload"), dict):
            target_room = str(row["payload"].get("target_room") or "").strip()
            if target_room.startswith("topic:"):
                topic = target_room[len("topic:"):]
        if (kind in web_sync.OUTSIDE_TOPIC_OPS and TOPIC_ID.fullmatch(topic)
                and (kind == "topic_fetch" or topic in web_sync.fetched(state, time.time()))):
            # A 直答话题 opened outside the owner's chats, which the page only shows once fetched: looked at and stopped in its
            # own chat; every other op stays in ``chat``, where it does not find the topic and refuses.
            outside = agent_command.outside_chat(read_object(topic_file(state, topic)))
            if outside:
                return outside
        shown = self.shown()
        if not shown or not TOPIC_ID.fullmatch(topic):
            return chat
        group = str(read_object(topic_file(state, topic)).get("chat_id") or "")
        if not group or group == chat or group not in shown:
            return chat
        if shown[group].get("left") and kind not in web_sync.LEFT_GROUP_OPS:
            raise ValueError("机器人已经不在那个群里，这个话题现在只能看")
        return group

    def topic(self, state, chat, key):
        """(app, ctx) of the owner's topic ``key``; ValueError when it is not one (unknown, another chat's, retired, the butler's).
        A project's lead is one too (``lead_topic``), so its question is answered, set aside and stopped from the page as on its card."""
        key = str(key or "")
        found = self.env.topics.target(state, key, chat)
        if found is None:
            return self.lead_topic(state, chat, key)
        app, ctx, _ = found
        return app, dataclasses.replace(ctx, topic_id=key)

    def lead_topic(self, state, chat, key):
        """(app, ctx) of the project's lead ``key`` in ``chat``: ``Topics.target`` gives none for a lead (its Traits row is no card
        target), so the context is the one the page's say to it takes (app/butler/butler_projects.py lead_target), the lead's topic as a
        click on its question card in Feishu reaches it. ValueError for any other topic, a lead of another chat, or projects off."""
        from covey.app.butler.butler_projects import lead_target
        record = projects.lead_record(state, key, chat) if key else {}
        found = lead_target(self.env, record) if record and record.get("chat_id") == chat else None
        if found is None or found[1].topic_id != key:
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        return found

    # -- say ---------------------------------------------------------------------------------------------------------------

    def _resolve_target_room(self, state, chat: str, payload: dict) -> str | None:
        """Resolve explicit ``payload.target_room`` ('butler' | 'lead:<pid>' | 'topic:<tid>'); None when omitted."""
        if "from_activity" in payload and not isinstance(payload.get("from_activity"), bool):
            raise ValueError("from_activity 要是布尔")
        raw = payload.get("target_room")
        if raw is None or raw == "":
            return None
        if not isinstance(raw, str) or len(raw) > 160:
            raise ValueError("目标房间不合法")
        target = raw.strip()
        if target == "butler":
            return butler_topic_id(chat)
        if target.startswith("lead:"):
            pid = target[len("lead:"):]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pid):
                raise ValueError("目标负责人不合法")
            record = projects.read_record(state, pid)
            lead_id = str(record.get("lead_topic_id") or "")
            if not record or str(record.get("chat_id") or "") != chat or not lead_id:
                raise ValueError("找不到对应的专项负责人")
            return lead_id
        if target.startswith("topic:"):
            tid = target[len("topic:"):]
            if not TOPIC_ID.fullmatch(tid) or is_butler_root_or_track(tid, chat) or projects.is_lead_topic(state, tid, chat):
                raise ValueError("目标话题不合法")
            return tid
        raise ValueError("目标房间不合法")

    @staticmethod
    def owner_label(state, chat) -> str:
        """The 发送者 line of the owner's words typed on the page in group ``chat``, as his message there starts
        (app/access.py sender_label): his name, as the Bridge has it."""
        return by_line.SENDER_HEAD + by_line.speaker(state, chat, "", True)

    def say(self, state, chat, row, payload) -> str:
        topic, text = str(row.get("topic_key") or ""), str(payload.get("text") or "").strip()
        delivery = str(payload.get("delivery") or "steer").strip().lower()
        if delivery not in ("steer", "queue"):
            raise ValueError("不支持的发送方式")
        target_job_id = _target_job_id(payload)
        files = web_files.listed(payload.get("files"))
        reuse_ids = web_files.listed_reuse_images(payload.get("reuse_images"))
        if not text and not files and not reuse_ids:
            raise ValueError("话是空的")
        if len(text) > SAY_CHARS:
            raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
        resolved_room = self._resolve_target_room(state, chat, payload)
        if resolved_room is not None:
            topic = resolved_room
        if self.collaborating(topic, payload):
            return self.say_collab(state, chat, {**row, "topic_key": topic}, payload)
        if resolved_room is None:
            topic = self.aimed(topic, payload)
        if is_butler_root_or_track(topic, chat):
            return self.tell_butler(chat, row, self.attach(state, butler_topic_id(chat), text, files, reuse_ids=reuse_ids))
        lead = projects.lead_record(state, topic, chat)
        app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
        target_live = None
        if delivery != "queue" and target_job_id is not None:
            steering = app.steering
            topic_jobs = self.runtime.jobs.topic_jobs(topic, chat)
            target = next((each for each in topic_jobs if int(each.job_id) == target_job_id), None)
            stage = steering.steer_stage(target) if target is not None else "ended"
            if target is None or getattr(target, "cancelled_before_start", False) or stage == "ended":
                other = supplement_target_of(topic_jobs, steering.steer_stage)
                if other is not None:
                    raise ValueError(f"那一轮（#{target_job_id}）已经结束，这条补充未并入 #{other.job_id}；如需继续请重新发送")
                raise ValueError(f"那一轮（#{target_job_id}）已经结束，这条补充未发送；如需开启新一轮请重新发送")
            if stage == "paused":
                raise ValueError(f"那一轮（#{target_job_id}）已暂停等待你的回答，这条补充未并入；请先查看问题再发送")
            target_live = target
        # A topic's words while its question waits answer it (``answer_with_words``), unless explicitly queued for a
        # later turn (``delivery == "queue"``, which pauses behind the open question until it is answered). A lead's
        # words are always a turn of their own and its question waits on, as in Feishu.
        asking = not lead and self.asking(state, chat, topic)
        if asking and delivery != "queue" and target_live is None:
            attachments_block = self.attach(state, topic, "", files, reuse_ids=reuse_ids) if (files or reuse_ids) else ""
            return self.answer_with_words(state, chat, topic, row, text, attachments=attachments_block)
        op_id = str(row.get("op_id") or "").strip()
        message = PREFIX + op_id
        owner = self.runtime.access.owner_id()
        remember_topic_message(state, topic, chat, message)
        where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if where.topic_id != topic:
            raise ValueError("这个话题现在不能收话")
        steering = app.steering
        # When target_job_id is given, only deliver to that running job; otherwise pick the active task for old clients.
        live = target_live if target_live is not None else supplement_target_of(
            self.runtime.jobs.topic_jobs(topic, chat), steering.steer_stage)
        steers = delivery != "queue" and live is not None and steering.steer_stage(live) != "paused"
        # Words that will be a turn of their own are checked before anything is done for them: a turn the topic's model
        # settings refuse fails here with why (the model, the budget, the budgets it has), and leaves no history line, no
        # project receipt and no attachment in the project's library behind. Not said in Feishu (Submission.refuse).
        refused = "" if steers else app.submission.precheck(where, chat, message)
        if refused:
            raise ValueError(refused)
        raw_text = text
        attachments_block = self.attach(state, topic, "", files, reuse_ids=reuse_ids) if (files or reuse_ids) else ""
        text = "\n\n".join(part for part in (raw_text, attachments_block) if part)
        if lead and attachments_block:
            project_context.owner_files(state, topic, chat, attachments_block, state / "topics" / topic / "incoming_media",
                                        self.runtime.log)
        if lead and lead.get("state") == projects.DONE:  # His words open a finished project again (a steer reaches no owner_turn).
            projects.update(state, lead["id"], project_loop.owner_spoke)
            avatars.reopen_lead(state, str(lead.get("chat_id") or chat), lead["id"])
            self._note_projects(op_id, str(lead["id"]))
        from covey.app.web import web_images

        project_loop.heard(state, topic, web_images.scrub(text))  # The owner's word in a project's thread: a receipt, as a Feishu message makes.
        # A group's topic (data contract v61): its model is told who speaks, as a message in the group starts (app/app.py).
        prompt = text if chat == self.runtime.access.owner_space() else self.owner_label(state, chat) + "\n\n" + text
        if steers:
            try:
                requeue = {
                    "text": text,
                    "prompt": prompt,
                    "topic": True,
                    **({"sender_id": owner} if owner else {}),
                    **({"address": projects.LEAD_ALIAS_PREFIX + str(lead["id"])} if lead else {}),
                }
                saved = steering.deliver_steer(where, live, prompt, message, shown=text,
                                               asked=message_words(text), requeue=requeue)
                _stamp_job_source_op(state, str(getattr(live, "message_id", "") or ""), op_id, supplement=True)
                inbound_ledger.note(state, message, "supplement", topic_id=topic, job_id=live.job_id,
                                    event={"chat_id": chat, "content": text})
                return (f"已并进排队中的任务 #{live.job_id}，它开始时一起处理" if (saved or {}).get("merged")
                        else f"已作为补充交给在做的任务 #{live.job_id}")
            except SteerUncertain:
                return "补充可能已经送到，没有重发；请到任务里看一眼"
            except SteerRefused as exc:
                if target_live is not None and steering.steer_stage(target_live) == "ended":
                    raise ValueError(f"那一轮（#{target_job_id}）已经结束，这条补充未发送；如需开启新一轮请重新发送") from exc
                self.runtime.log(f"web say queued instead job=#{live.job_id}: {exc}")
            refused = app.submission.precheck(where, chat, message)  # Not taken by the task: a turn of its own after all.
            if refused:
                raise ValueError(refused)
        append_history(where.history_path, "user", text, {
            "message_id": message,
            "chat_id": chat,
            **({"sender_id": owner} if owner else {}),
            **({"source_op": op_id} if op_id else {}),
        })
        try:
            queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=prompt, sender_id=owner)
        except HarnessChanged:
            lead = projects.lead_record(state, topic, chat)
            try:
                app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
                where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
                if where.topic_id != topic:
                    raise ValueError("这个话题现在不能收话")
                queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=prompt, sender_id=owner)
            except (HarnessChanged, RetiredHarness) as exc:
                raise ValueError("话题配置已变化，本轮未入队，请重试") from exc
        if queued is not None:
            _stamp_job_source_op(state, message, op_id)
        inbound_ledger.note(state, message, "job" if queued is not None else "not_queued", topic_id=topic,
                            job_id=getattr(queued, "job_id", None), event={"chat_id": chat, "content": text})
        if queued is None:
            raise ValueError("话题现在排不上这一轮，话已记进历史但没有开始")
        if delivery == "queue" and asking:
            return "话题正在等你回答问题，已排到待执行队列，将在答完问题后按顺序执行"
        if delivery == "queue" and live is not None and steering.steer_stage(live) != "ended":
            ahead = getattr(queued, "steer_target_job_id", 0) or getattr(live, "job_id", 0)
            return f"已排到下一轮，将在 #{ahead} 结束后执行" if ahead else "已排到下一轮"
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
        integrator, no quote of a collaboration): the page's ``route`` sends that to the one picked (the butler's desk when it is the butler), so a topic_key
        that is someone else is the page's slip, and the one the owner picked is whom he spoke to (T1122: words to a lead went to the butler).
        A quote of a plain row does not change it (core/collab.py route: one picked is rule 5, before the quote's rule 4); a quote of a
        collaboration goes to ``say_collab`` before this."""
        picked = self.picked(payload)
        if (payload.get("room") is not True or len(picked) != 1 or picked[0] == topic or payload.get("integrator")
                or self.quoted_collab(payload)):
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
        """The Bridge's ``collab`` part (app/collab/collab_flow.py Collaboration; ButlerEnv.collab), None without one."""
        return getattr(self.env, "collab", None)

    def collab_ready(self):
        """The part, when COVEY_COLLAB is on and the Bridge has it; ValueError (said to the page) otherwise."""
        from covey.app.collab import collab_checks
        if not turn_source.enabled():
            raise ValueError(collab_checks.OFF)
        if self.collab is None:
            raise ValueError("当前服务未启用协作功能")
        return self.collab

    def collab_ctx(self, state, chat, topic=""):
        """The context ``Collaboration`` is called with: the integrator's own when it is a topic, else the default app's."""
        found = self.env.topics.target(state, topic, chat) if topic else None
        if found is not None:
            return found[1]
        from covey.app.web.web_launch import base_app
        return base_app(self.env)[1]

    def say_collab(self, state, chat, row, payload) -> str:
        """The page's say with several picked or a quote of a collaboration: ``route`` (core/collab.py) decides, as it does in Feishu."""
        from covey.app.collab import collab_checks as checks
        topic, text = str(row.get("topic_key") or ""), str(payload.get("text") or "").strip()
        room = payload.get("room") is True or payload.get("from_activity") is True
        picked, quoted = self.picked(payload), self.quoted_collab(payload)
        gateway = self.collab_ready()

        def who(key):
            found = checks.participant(state, chat, key)
            if found is None:
                raise ValueError(f"{str(key)[:12]} 不能参与协作（不在你的私聊里，或是代答话题）")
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
            quoted_by = checks.participant(state, chat, str(raw.get("topic_key")))
            quote = collab.Quote(of=quoted_by) if quoted_by is not None else None
        integrator = who(str(payload.get("integrator"))) if payload.get("integrator") else None
        route = collab.route(collab.Entry(where=collab.ROOM if room else collab.IN_TOPIC, here=here, mentions=mentions, quote=quote,
                                          integrator=integrator))

        def label(key):
            return checks.label(state, chat, who(key))
        plain = {key: value for key, value in payload.items() if key not in ("to", "integrator", "quote", "target_room")}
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
            note = f"（用户在网页上点了 {names}，想请他们办这件事：先找出这件事归谁，再按他的意思办。）\n"
            router_reuse = web_files.listed_reuse_images(payload.get("reuse_images"))
            return self.tell_butler(chat, row, self.attach(
                state, butler_topic_id(chat), note + text, web_files.listed(payload.get("files")),
                **({"reuse_ids": router_reuse} if router_reuse else {}),
            ))
        ctx = self.collab_ctx(state, chat, route.owner)
        if route.collab and not picked:  # His words to the collaboration, no one picked: its integrator takes them as it takes his words.
            return self.say(state, chat, {**row, "topic_key": route.owner}, plain)
        files = web_files.listed(payload.get("files"))
        reuse_ids = web_files.listed_reuse_images(payload.get("reuse_images"))
        if files or reuse_ids:
            text = self.attach(
                state, route.owner or topic or ctx.topic_id, text, files,
                **({"reuse_ids": reuse_ids} if reuse_ids else {}),
            )
        if route.collab:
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

    def attach(self, state, topic, text, files, *, reuse_ids=()) -> str:
        """``text`` with ``files`` (and any reused historical images ``reuse_ids``) saved under the topic's
        incoming_media and listed after it; ``text`` itself without attachments."""
        if not files and not reuse_ids:
            return text
        media_dir = state / "topics" / topic / "incoming_media"
        items = []
        if files:
            if self.fetch is None:
                raise ValueError("Covey 现在取不到网页上的附件")
            items.extend(web_files.fetch(self.fetch, media_dir, files))
        if reuse_ids:
            items.extend(web_files.copy_reused(state, media_dir, reuse_ids))
        return web_files.with_files(text, items) if items else text

    def switch(self, state, chat, row, payload) -> str:
        from covey.app.web import web_switch
        topic = str(row.get("topic_key") or "")
        if is_butler_root(topic, chat):
            raise ValueError("管家的配置在设置的「模型」里改")
        if not self.runtime.access.is_owner(self.runtime.access.owner_id()):
            raise ValueError("只有机器人的使用者能换配置")
        return web_switch.switch(self.env, row.get("op_id"), chat, topic, payload)

    def lead_app(self, state, record):
        """The Harness app of the project's lead, whose topic is the page's say target as the project card's quoted reply is in Feishu
        (app/butler/butler_projects.py lead_target); ValueError for a project that was cancelled or whose lead cannot be spoken to (a finished
        one takes the owner's words and opens again, ``say``)."""
        from covey.app.butler.butler_projects import lead_target
        if record.get("state") == projects.CANCELLED:
            raise ValueError("这个专项已经取消，负责人不再收话")
        found = lead_target(self.env, record)
        if found is None:
            raise ValueError("这个专项的负责人话题读不到，话没有发出")
        return found[0]

    def tell_butler(self, chat, row, text) -> str:
        """``text`` as the owner's message at the top level of the private chat (``hear``); the butler's route is the one a Feishu
        message takes. ValueError (said to the page) when the butler is off or cannot take it."""
        owner = self.runtime.access.owner_id()
        if self.hear is None or not owner:
            raise ValueError("管家现在收不了网页上的话")
        op_id = str(row.get("op_id") or "").strip()
        message = PREFIX + op_id
        event = {"message_id": message, "chat_id": chat, "chat_type": "p2p", "sender_id": owner, "sender_type": "user",
                 "message_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False),
                 REPLY_CONTEXT: True, "create_time": str(int(time.time() * 1000)),
                 **({"source_op": op_id} if op_id else {})}
        why = self.hear(event)
        if why:
            raise ValueError(why)
        if self.env.state_dir and op_id:
            _stamp_job_source_op(Path(self.env.state_dir), message, op_id)
        return "已交给管家"

    def web_by(self, row):
        """The AnswerBy (app/answers.py) of an answer given on the web page: the owner's (the page is his), through the web,
        its op id the message it came in by (WAVE12 C2)."""
        return AnswerBy(party=turn_source.PARTY_OWNER, channel=WEB, open_id=self.runtime.access.owner_id(),
                        message_id=PREFIX + str(row.get("op_id")))

    def answer_with_words(self, state, chat, topic, row, text, attachments="") -> str:
        """The owner's words to a topic waiting on a question, as a message in its thread in Feishu: the answer of the one question waiting
        (written, as the card's answer box takes it); several, or one the lead holds, are refused and stay open. Local attachment
        paths stay in the dedicated attachments field rather than ``answer_0`` so cards and decisions never record raw paths."""
        from covey.app.web import web_images
        from covey.core import board_read as board_read_model
        from covey.core.store import directory_store

        pending = sorted((record for _, record in directory_store(state / "questions").query(chat_id=chat, topic_id=topic, status="pending")
                          if record.get("status", "pending") == "pending"),
                         key=lambda record: record.get("created_at") or 0)
        if any(triage.held(record) for record in pending):
            raise ValueError("这个问题还在专项负责人手上，到时间会转给你")
        waiting = [record for record in pending if board_read_model.question_state(state, record).asks_owner]
        if not waiting:
            raise ValueError("问题卡片还没发出来，暂时无法作为问题回答提交")
        if len(waiting) != 1 or len(waiting[0].get("questions") or []) != 1:
            raise ValueError("有几道题在等你，请在题目里逐题回答；如果不想逐题答、只发补充说明，可在题目下方填写后提交")
        record = waiting[0]
        token = str(record.get("token"))
        app, ctx = self.topic(state, chat, topic)
        answer_text = str(text or "").strip() or web_images.scrub(attachments)
        fields = {"answer_0": answer_text, **({ATTACHMENTS: attachments} if attachments else {})}
        try:
            app.questions.submit_answer(ctx, chat, token, fields, PREFIX + str(row.get("op_id")),
                                        by=self.web_by(row))  # The page is the owner's.
        except ValueError:
            latest = read_object(state / "questions" / (token + ".json"))
            if latest and latest.get("status", "pending") != "pending":
                first = (latest.get("questions") or [{}])[0]
                qid = str(first.get("id") or "0") if isinstance(first, dict) else "0"
                return self.settled(state, latest, {"answers": {qid: answer_text}})
            raise
        return "已作为这道题的回答交给任务"

    @staticmethod
    def asking(state, chat, topic) -> bool:
        """Whether a question of ``topic`` is shown to the owner and waits for the answer."""
        from covey.core import board_read as board_read_model
        from covey.core.store import directory_store
        return any(board_read_model.question_state(state, row).asks_owner
                   for _, row in directory_store(state / "questions").query(chat_id=chat, topic_id=topic, status="pending"))

    def auto_control(self, state, chat, row, record, *, override=False) -> str:
        """停下来 (or, ``override``, 改选) of a card that went on by itself, as its card's buttons do (app/clicks/task_controls.py
        ``stop_auto``, ``override_auto``): marked on the card, and the turn its answer started stopped, forwarded to the task
        runner that has it. The page's 设置 (its list of the cards that went on lately) and the topic's settled card read the
        record after it. ValueError for a card that did not go on by itself."""
        token, topic = str(record.get("token") or ""), str(record.get("topic_id") or "")
        if not night_auto_advance.auto_answered(record):
            raise ValueError("这张问题卡不是自动推进的，没有可停或可改选的")
        app, ctx = self.topic(state, chat, topic)
        event, owner = PREFIX + str(row.get("op_id")), self.runtime.access.owner_id()
        settled = night_auto_advance.settled_state(record, "")
        if override:
            if settled == night_auto_advance.OVERRIDDEN_STATE:
                return "之前已经改选过了，新问题卡在等你重选"
            app.controls.override_auto(ctx, chat, token, event, owner, by="web")
            return "已撤回自动选的推荐项，停掉了接着做的那一轮；新问题卡已发出，请重新选"
        if settled in (night_auto_advance.OVERRIDDEN_STATE, night_auto_advance.STOPPED_STATE):
            return "这次自动推进之前已经停下来了"
        app.controls.stop_auto(ctx, chat, token, event, owner, by="web")
        return "已停下来：这次自动推进接着做的那一轮已叫停；要继续，直接在话题里说"

    # -- answer ------------------------------------------------------------------------------------------------------------

    def answer(self, state, chat, row, payload) -> str:
        token, topic = str(payload.get("token") or ""), str(row.get("topic_key") or "")
        if not TOKEN.fullmatch(token):
            raise ValueError("没有问题编号")
        record = read_object(state / "questions" / (token + ".json"))
        if not record or record.get("chat_id") != chat or (topic and record.get("topic_id") != topic):
            raise ValueError("这个问题不认识，或不属于你的私聊")
        if payload.get("restore") is True or payload.get("aside") is True:
            return self.aside(state, chat, row, record, restore=payload.get("restore") is True)
        if payload.get("hold_auto") is True:
            topic_id = str(record.get("topic_id") or topic)
            app, ctx = self.topic(state, chat, topic_id)
            if not app.questions.hold_night_auto(ctx, chat, token, PREFIX + str(row.get("op_id"))):
                return "本题已暂停自动推进，会一直等你回复"
            return night_auto_advance.HELD_HINT
        if payload.get("stop_auto") is True or payload.get("override_auto") is True:
            return self.auto_control(state, chat, row, record, override=payload.get("override_auto") is True)
        if record.get("status", "pending") != "pending":
            return self.settled(state, record, payload)
        if triage.held(record):
            raise ValueError("这个问题还在专项负责人手上，到时间会转给你")
        topic = str(record.get("topic_id") or topic)
        if is_butler_root(topic, chat):
            raise ValueError("管家的问题请在飞书里回答" if self.runtime.access.feishu_deliverable(chat)
                             else "管家的问题请直接在大厅对话中回复")
        app, ctx = self.topic(state, chat, topic)
        note = payload.get("note")
        note = str(note).strip() if isinstance(note, str) else ""
        # Files sent with the answer (data contract v100), saved under the topic's incoming_media as a say's are: a file that
        # cannot be taken fails the whole answer here, before anything of it is saved or sent, and the question waits on.
        files = web_files.listed(payload.get("files"))
        reuse_ids = web_files.listed_reuse_images(payload.get("reuse_images"))
        if payload.get("delegate") is True:
            delegate_fields(record)  # A question that cannot be delegated is refused before its files are taken.
        media_dir = state / "topics" / topic / "incoming_media"
        kept = {path.name for path in media_dir.iterdir()} if (files or reuse_ids) and media_dir.is_dir() else set()
        attachments = self.attach(state, topic, "", files, reuse_ids=reuse_ids)
        if (files or reuse_ids) and not attachments:
            raise ValueError("附件取不到：复用的历史图片已经不在了，删掉重选")
        try:
            if payload.get("delegate") is True:
                fields, done = delegate_fields(record, {SUPPLEMENT: note, ATTACHMENTS: attachments}), "已交给任务自行决定"
            # ``skip``, and ``ask`` from a page before v29 (先问一句 folded into 提交回答): the 补充说明 alone.
            # ``ask``: a page before v29 (old contract R4); retire when every page in use says ``contract`` 29 or newer (core/web_sync.py CONTRACT_VERSION, docs/compat.md 弃用预告).
            elif payload.get("skip") is True or payload.get("ask") is True:
                try:
                    fields = skip_all_fields(record.get("questions") or [], {SUPPLEMENT: note, ATTACHMENTS: attachments})
                except AnswerIncomplete:
                    raise ValueError("补充说明是空的：写上你想说的再提交") from None
                done = "补充说明已交给任务（题目算没答）" if note else "附件已交给任务（题目算没答）"
            else:
                fields = answer_fields(record, payload.get("answers"), note, owner=True, attachments=attachments)
                unanswered = not any(key.startswith(("option_", "answer_")) for key in fields)
                done = "补充说明已交给任务（题目算没答）" if note and unanswered else "答案已交给任务"
        except ValueError:
            # A form that is no answer yet leaves no file behind: the ones this answer saved go (none another took before it).
            for item in parse_attachment_block(attachments):
                if Path(item.path).name not in kept:
                    Path(item.path).unlink(missing_ok=True)
            raise
        try:
            app.questions.submit_answer(ctx, chat, token, fields, PREFIX + str(row.get("op_id")), by=self.web_by(row))
        except ValueError:
            latest = read_object(state / "questions" / (token + ".json"))
            if latest and latest.get("status", "pending") != "pending":
                return self.settled(state, latest, payload)
            raise
        if attachments:  # A file to a project's lead goes into its library, as one said to it does (``say``); others: nothing.
            project_context.owner_files(state, topic, chat, attachments, state / "topics" / topic / "incoming_media",
                                        self.runtime.log)
        return done

    def aside(self, state, chat, row, record, *, restore=False) -> str:
        """不处理 (or, ``restore``, its 撤销) on the question ``record`` as its card's button does (app/questions/questions.py set_aside, restore):
        off 等你 with every question 不回答此题, told to the topic's next turn; until then 撤销 opens it again. A question that waits no
        more and was not set aside is refused as an answer to it is (``settled``)."""
        token, topic = str(record.get("token") or ""), str(record.get("topic_id") or "")
        if is_butler_root(topic, chat):
            raise ValueError("管家的问题请在飞书里处理" if self.runtime.access.feishu_deliverable(chat)
                             else "管家的问题请直接在大厅对话中处理")
        status = record.get("status", "pending")
        if restore and status == "pending":
            return "这组题已经在等你了"
        if status not in ("pending", SET_ASIDE):
            if not restore and status == "answered" and record.get("response_kind") == SET_ASIDE:
                return "这组题之前已选过暂不处理，已告知模型"
            return self.settled(state, record, {"skip": True} if not restore else {})
        if not restore and triage.held(record):
            raise ValueError("这个问题还在专项负责人手上，到时间会转给你")
        app, ctx = self.topic(state, chat, topic)
        event = PREFIX + str(row.get("op_id"))
        if restore:
            if not app.questions.restore(ctx, chat, token, event):
                latest = read_object(state / "questions" / (token + ".json"))
                if latest and latest.get("status", "pending") != "pending":
                    return self.settled(state, latest, {})
                return "这组题已经在等你了"
            return "已撤销：这组题回到“等你”"
        if not app.questions.set_aside(ctx, chat, token, event, by=self.runtime.access.owner_id()):
            return "这组题已经先不管了"
        return "先不管了：每题记为不回答，话题下一轮开始时告诉模型；在那之前可以撤销"

    @staticmethod
    def settled(state, record, payload) -> str:
        """The answer to a question that no longer waits: the same answer the owner gave it already is done (a second click,
        or the page showing the form until its next push; files sent again among the ones it was given with), nothing sent
        again; any other is refused with who closed the question and how, and what to do now (app/web/web_pairing.py
        settled_words)."""
        from covey.app.web import web_pairing
        from covey.core.store import directory_store
        topic = str(record.get("topic_id") or "")
        status = record.get("status", "pending")
        note = str(payload.get("note") or "").strip() if isinstance(payload.get("note"), str) else ""
        # Files sent again (data contract v100) are the same answer's only when each is among the files it was given with.
        sent = ([f"/web-{each['id'][:16]}-" for each in web_files.listed(payload.get("files"))]
                + [f"/web-reuse-{each[:16]}-" for each in web_files.listed_reuse_images(payload.get("reuse_images"))])
        saved_files = str(record.get("attachments") or "")
        same_files = all(prefix in saved_files for prefix in sent)
        if status in ("answered", "submitting") and triage.of(record).get("state") != triage.ANSWERED:
            if record.get("response_kind") == "delegate" and payload.get("delegate") is True:
                saved_note = str(record.get("supplement") or "").strip()
                if note == saved_note and same_files:
                    return ("同样的“交给你定”已提交，正在交给任务，这次没有重复发送" if status == "submitting"
                            else "这题你已经点了“交给你定”，已经交给任务，这次没有重复发送")
            if record.get("response_kind") == "feedback":
                saved_note = str(record.get("feedback") or record.get("supplement") or "").strip()
                feedback_only = payload.get("skip") is True or payload.get("ask") is True or not payload.get("answers")
                if feedback_only and note and note == saved_note:
                    return ("同样的补充说明已提交，正在交给任务，这次没有重复发送" if status == "submitting"
                            else "同样的补充说明已经提交给任务，这次没有重复发送")
            elif payload.get("skip") is not True and payload.get("ask") is not True:
                try:
                    given = submitted_answer(record, answer_fields(record, payload.get("answers"), note, owner=True,
                                                                   attachments=saved_files if sent else ""))[0]
                except (ValueError, KeyError, TypeError):
                    given = None
                saved_note = str(record.get("supplement") or "").strip()
                if given is not None and given == record.get("answers") and note == saved_note and same_files:
                    return ("同样的回答已提交，正在交给任务，这次没有重复发送" if status == "submitting"
                            else "这题你已经答过同样的答案，已经交给任务，这次没有重复发送")
        records = topic_job_records(state, topic) if topic else []
        rows = [row for _, row in directory_store(state / "questions").query(topic_id=topic)] if topic else []
        raise ValueError(web_pairing.settled_words(record, records, rows))

    # -- launch ------------------------------------------------------------------------------------------------------------

    def launch(self, state, chat, row, payload) -> str:
        """A new topic with the choices made on the page (app/web/web_launch.py launch), the owner's only (app/access.py
        ``is_owner``); ``done`` says 已开 T23「…」：直接开工."""
        from covey.app.web import web_launch
        if not self.runtime.access.is_owner(self.runtime.access.owner_id()):
            raise ValueError("只有机器人的使用者能开话题")
        op_id = row.get("op_id")
        answer = web_launch.launch(self.env, op_id, chat, payload, fetch=self.fetch)
        rec = read_object(web_launch.record_path(state, op_id))
        if rec.get("project_key") and rec.get("joined"):
            self._note_projects(str(op_id or ""), str(rec["project_key"]))
        return answer

    def opened_topic(self, row) -> str:
        """The topic a ``launch`` row opened ('' for none): the push builds it on its next step, so the page can open it at once."""
        from covey.app.web import web_launch
        if row.get("kind") != "launch" or not self.env.state_dir:
            return ""
        return str(read_object(web_launch.record_path(self.env.state_dir, row.get("op_id"))).get("topic_id") or "")

    # -- dismiss -----------------------------------------------------------------------------------------------------------

    def dismiss(self, state, chat, row, payload) -> str:
        """不管了 on the page: the topic taken off the board as 不管了 on the 看板 card does it (app/panels/pins.py ``dismiss``, the
        board's record; no job or question changes), so the 看板, 手上的事 and the next push (``board`` "") all leave it. With the
        board off too (COVEY_PINNED_TOPICS=0): every reader leaves out what the record took off (app/panels/pins.py look)."""
        from covey.app.panels.pins import dismiss
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        if chat != self.runtime.access.owner_space():
            # A group's topic (data contract v61): a group keeps no board record of its own (app/panels/pins.py record_path would
            # be the private chat's), so it is kept in the group's record, which the page's reading of the group's board leaves out.
            before = spaces.read_space(state, chat).get("dismissed") or {}
            self.runtime.access.note_group(chat, dismissed={topic: {"group": "waiting", "at": time.time(), "by": "card"}})
            self.groups_changed()
            return "已经拿掉了" if topic in before else "已从看板拿掉"
        return "已从看板拿掉" if dismiss(state, chat, [topic], time.time(), "waiting") else "已经拿掉了"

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
        topic or a retired one."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能置顶话题")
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
            if data.get("proxy") or data.get("retired") == "desk":
                raise ValueError("这个话题不能置顶")
        changed = topic_pins.set_pin(state, chat, topic, pinned, at=payload.get("at"))
        if pinned:
            return "已置顶" if changed else "已经置顶了"
        return "已取消置顶" if changed else "本来就没置顶"

    # -- topic_fetch -------------------------------------------------------------------------------------------------------

    def topic_fetch(self, state, chat, row, payload) -> str:
        """取回 on the page (v68): the owner's topic older than TOPIC_DAYS, which the page lists only in its 历史话题目录, is kept on the
        page FETCH_DAYS from now (core/web_sync.py fetch) and built at once (the op's touch, app/web/web_sync.py). Only a topic of
        ``chat`` (his private chat, or the group it is in) that is not a 代答 one; since v95 also a 直答话题 opened outside his chats,
        which ``chat_for`` gives its own chat (the page opens it from the state under its message in a plugin's chat)."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能取回话题")
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        if data.get("proxy"):
            raise ValueError("代答的话题不在网页上")
        # Quiet a month, its records may all have gone to jobs/archive/ (core/job_archive.py): the build of the op's touch reads
        # them where they are (core/jobs.py topic_window), none moved back.
        return "已取回网页，稍等就能看到它的对话" if web_sync.fetch(state, topic, time.time()) else "已经取回过了，正在刷新它的对话"

    # -- steps_fetch -------------------------------------------------------------------------------------------------------

    def turn_record(self, state, chat, row, payload):
        """The job record of the turn ``payload.job_id`` of the topic ``row.topic_key`` (the butler's, a project's lead or one of
        ``chat``'s, never a 代答 one) the read-only fetches (``steps_fetch``, ``artifact_fetch``) read; None when this machine keeps
        none. ValueError for a topic or a job id that is not one."""
        topic = str(row.get("topic_key") or "")
        job_id = str(payload.get("job_id") or "").strip()
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not (job_id.isascii() and job_id.isdigit()):
            raise ValueError("缺少有效的任务编号")
        if not is_butler_root(topic, chat):
            is_lead = (bool(projects.lead_record(state, topic, chat))
                       or any(str(rec.get("lead_topic_id") or "") == topic for rec in projects.records(state, chat)))
            if not is_lead:
                data = read_object(topic_file(state, topic))
                if not data or data.get("chat_id") != chat:
                    raise ValueError("这个话题不认识，或不在你的私聊里")
                if data.get("proxy"):
                    raise ValueError("代答的话题不在网页上")
        record = next((each for each in topic_job_records(state, topic, chat_id=chat)
                       if str(each.get("job_id") or "") == job_id), None)
        if record is None:
            found = find_job_record(state, job_id)
            if found and str(found.get("topic_id") or "") == topic and str(found.get("chat_id") or "") == chat:
                record = found
        return record

    def steps_fetch(self, state, chat, row, payload) -> str:
        """Full steps and progress notes of one turn (data contract v70 ``steps_fetch``): read-only on-demand lookup."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能查看完整步骤")
        record = self.turn_record(state, chat, row, payload)
        if record is None:
            raise ValueError("找不到这一轮的本地记录，暂时只能查看已同步步骤")
        snapshot = None
        key = str(record.get("key") or "")
        if key and record.get("status") in NOT_ENDED:
            book = live.book()
            if book is not None:
                try:
                    snapshot = book.trace(trace_path(state, key).stem)
                except (OSError, ValueError):
                    snapshot = None
        if not snapshot:
            snapshot = load_trace(state, record)
        if not isinstance(snapshot, dict) or not snapshot:
            raise ValueError("这一轮的完整轨迹文件已清理，暂时只能查看已同步步骤")
        result = web_turns.full_process(snapshot, max_bytes=self.steps_max_bytes())
        if not result["steps"] and not result.get("progress_notes"):
            raise ValueError("这一轮没有可展示的执行步骤")
        self._set_op_data(str(row.get("op_id") or ""), result)
        if result["complete"]:
            return f"已加载全部 {result['total_steps']} 步"
        return str(result.get("notice") or f"已加载最近 {len(result['steps'])} 步（共 {result['total_steps']} 步）")

    # -- stuck_look --------------------------------------------------------------------------------------------------------

    def stuck_look(self, state, chat, row, payload) -> str:
        """Read-only diagnostic look for web UI (B1/B7): inspects one running topic's processes, log and progress via
        app/turns/stuck_check.py when ``topic_key`` is given, or returns the running/maybe_stuck overview when omitted.
        Never stops, kills or mutates any task."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能查看运行诊断")
        op_id = str(row.get("op_id") or "")
        topic = str(row.get("topic_key") or "").strip()
        if not topic:
            data = stuck_check.running_diagnostics(state, chat_id=chat)
            self._set_op_data(op_id, data)
            return (f"当前运行中 {data['running_count']} 个，疑似卡住 {data['maybe_stuck_count']} 个，"
                    f"超 24 小时 {data['over_24h_count']} 个")
        if payload.get("job_id") is not None and str(payload.get("job_id")).strip():
            record = self.turn_record(state, chat, row, payload)
        else:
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
            records = topic_job_records(state, topic, chat_id=chat)
            record = next((each for each in reversed(records) if each.get("status") in RUNNING), None)
        if record is None:
            raise ValueError("当前话题没有正在运行的任务")
        if record.get("status") not in RUNNING:
            ended = {
                "mode": "topic",
                "job_id": record.get("job_id"),
                "status": str(record.get("status") or ""),
                "ended": True,
                "verdict": f"任务 #{record.get('job_id')} 已经结束了，不用再看。",
                "lines": [],
                "checked_at": int(time.time()),
            }
            self._set_op_data(op_id, ended)
            return ended["verdict"]
        found = stuck_check.facts(state, record)
        view = stuck_check.diagnostic_view(found, job_id=record.get("job_id"), status=record.get("status"))
        self._set_op_data(op_id, view)
        return view["verdict"]

    # -- im_assist (data contract v93) -------------------------------------------------------------------------------------

    def im_assist(self, state, chat, row, payload) -> str:
        """The chat area's AI summary or reply draft (app/web/web_im_assist.py): read-only, in its own lane (app/web/web_sync.py
        ``im-assist``) so a model's minute never holds up the chat's reads. The answer rides the ack's data; a model that cannot
        answer is ``done`` with ``ok: false`` saying why (the page shows it by the button), only a payload that does not hold
        is ``failed``."""
        for key in ("topic_key", "project_key"):
            if row.get(key):
                raise ValueError("im_assist 不带 topic_key 和 project_key")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能用聊天区的 AI 辅助")
        req = web_im_assist.request(payload)
        data = web_im_assist.answer(req, topics=self.env.topics, state_dir=state, log=self.runtime.log)
        self._set_op_data(str(row.get("op_id") or ""), data)
        if not data["ok"]:
            return data["error_text"]
        return "已写好摘要" if req.mode == "summary" else "已拟好回复草稿"

    # -- artifact_fetch ----------------------------------------------------------------------------------------------------

    def artifact_fetch(self, state, chat, row, payload) -> str:
        """What the page shows of one file of a turn's 产物 (data contract v88 ``artifact_fetch``, app/web/web_artifacts.py), read-only:
        the file is the job's own by its ``key`` (or, for a turn the page got before keys, its only file of that ``name``), never a
        path the page says. A file that is not shown is a ``fallback`` with its reason, still a done operation."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能打开产物")
        key = str(payload.get("key") or "").strip()
        name = str(payload.get("name") or "").strip()
        mode = str(payload.get("mode") or "preview")
        if key and not ARTIFACT_KEY.fullmatch(key):
            raise ValueError("产物编号不对")
        if not key and not 0 < len(name) <= web_turns.NAME_CHARS:
            raise ValueError("缺少产物编号")
        if mode not in web_artifacts.MODES:
            raise ValueError("不认识的打开方式")
        record = self.turn_record(state, chat, row, payload)
        if record is None:
            raise ValueError("找不到这一轮的本地记录，请在飞书云空间打开产物")
        raw = artifact_policy.find_artifact(record, key=key, name=name)
        if raw is None:
            data = {"key": key, "name": name, "ext": Path(name).suffix.lower(), "kind": "fallback", "reason": "not_found",
                    "message": "这一轮的产物里找不到这个文件（记录变了，或同名的不止一个），请在飞书云空间打开"}
        else:
            data = web_artifacts.fetch(state, record, raw, mode, self.put_image, self.put_file)
        self._set_op_data(str(row.get("op_id") or ""), data)
        if data["kind"] == "fallback":
            return data["message"]
        if data["kind"] == "text" and data["truncated"]:
            return f"文件有 {data['size'] // 1024} KB，只取了{'末尾' if data['slice'] == 'tail' else '开头'} {data['shown_bytes'] // 1024} KB"
        return {"text": "已取回", "image": "图片已送到网页", "file": "文件已送到网页，可以下载"}[data["kind"]]

    # -- share_doc ---------------------------------------------------------------------------------------------------------

    def share_doc(self, state, chat, row, payload) -> str:
        """Export selected conversation content to a Feishu cloud document (data contract v71 ``share_doc``)."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能导出飞书文档")
        if not self.runtime.access.channel_enabled("feishu"):
            raise ValueError("当前未启用飞书通道，无法导出飞书云文档")
        raw_title = " ".join(str(payload.get("title") or "").split())
        title = raw_title[:99] + "…" if len(raw_title) > 100 else raw_title
        markdown = str(payload.get("markdown") or "").strip()
        if not markdown:
            raise ValueError("要导出的内容不能为空")
        if len(markdown.encode("utf-8")) > 200_000:
            raise ValueError("导出内容太长（最多 200 KB），请减少勾选的轮次")
        exported = reply_docs.export_markdown_doc(
            state, getattr(self.env, "profile", ""), markdown, title=title or "Covey 对话分享", log=self.runtime.log,
            owner=(self.runtime.access.owner_id(), self.runtime.access.feishu_owner_chat()),
        )
        self._set_op_data(str(row.get("op_id") or ""), exported)
        return f"已生成飞书文档：{exported['title']}"

    # -- topic_rename ------------------------------------------------------------------------------------------------------

    def topic_rename(self, state, chat, row, payload) -> str:
        """改名 on the page (v60, core/topics.py set_topic_title): ``payload.title`` names the owner's topic, "" gives it back its
        own title. Only the owner's own topics of his private chat: not the butler's or a project's lead (a project is renamed
        on its card)."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能给话题改名")
        topic = str(row.get("topic_key") or "")
        title = payload.get("title")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not isinstance(title, str):
            raise ValueError("名字要是文字")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        found = projects.topic_project(state, topic)
        if is_butler_root(topic, chat) or (found is not None and found.role == projects.LEAD):
            raise ValueError("管家和负责人的对话不能改名；专项在专项卡上改名")
        cleaned = " ".join(title.split())
        if len(cleaned) > TITLE_CHARS:
            raise ValueError(f"名字太长（最多 {TITLE_CHARS} 个字）")
        changed = set_topic_title(state, topic, cleaned)
        if not cleaned:
            return "已恢复成自动的标题" if changed else "本来就是自动的标题"
        return f"已改名：{topic_title(state, topic)}" if changed else "名字没变"

    # -- topic_move --------------------------------------------------------------------------------------------------------

    def topic_move(self, state, chat, row, payload) -> str:
        """Move an ordinary private-chat topic into/between projects or out to independent (v66, app/project/project_members.py move_topic)."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能调整话题归属")
        if not projects.enabled():
            raise ValueError("专项功能未开启，无法调整话题归属")
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        owner_chat = self.runtime.access.owner_space()
        if chat != owner_chat:
            raise ValueError("群里的话题不能归入专项")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != owner_chat:
            raise ValueError("这个话题不认识，或不在你的私聊里")
        if is_butler_root(topic, owner_chat):
            raise ValueError("大厅管家话题不能移动归属")
        found = projects.topic_project(state, topic)
        if (found is not None and found.role == projects.LEAD) or any(
            r.get("lead_topic_id") == topic for r in projects.records(state, owner_chat)
        ):
            raise ValueError("专项负责人主话题不能移动归属")
        if data.get("proxy"):
            raise ValueError("代答话题不能移动归属")
        if data.get("retired"):
            raise ValueError("已下线的话题不能移动归属")
        raw_target = payload.get("project_key")
        if raw_target is None or raw_target == "":
            target_pid = None
        elif isinstance(raw_target, str) and projects.valid_id(raw_target):
            target_rec = projects.read_record(state, raw_target)
            if not target_rec or target_rec.get("chat_id") != owner_chat:
                raise ValueError("目标专项不认识，或不在你的私聊里")
            if projects.state_of(target_rec) not in (projects.ACTIVE, projects.PAUSED):
                raise ValueError("目标专项已经结束，不能再归入话题")
            target_pid = raw_target
        else:
            raise ValueError("目标专项编号格式不对")
        changed, old_pid, new_pid = project_members.move_topic(state, topic, target_pid, by="owner", log=self.runtime.log)
        if not changed:
            return "归属没变"
        self._note_projects(str(row.get("op_id") or ""), old_pid, new_pid)
        if new_pid is None:
            return "已移出专项"
        raw_name = str((projects.read_record(state, new_pid) or {}).get("name") or new_pid)
        name = raw_name if len(raw_name) <= 30 else raw_name[:29] + "…"
        return f"已归入专项「{name}」"

    # -- project_rename ----------------------------------------------------------------------------------------------------

    def project_rename(self, state, chat, row, payload) -> str:
        """Rename a project from the page (v66, core/projects.py set_name): writes name_by='owner' and preserves updated_at."""
        if not projects.enabled():
            raise ValueError("专项功能未开启，无法给专项改名")
        record = self.owned_project(state, chat, row, "改名")
        if projects.state_of(record) == projects.CANCELLED:
            raise ValueError("已取消的专项不能改名")
        title = payload.get("title")
        if not isinstance(title, str):
            raise ValueError("名字要是文字")
        pid = str(record["id"])
        changed, name = projects.set_name(state, pid, title, by="owner")
        if changed:
            self._note_projects(str(row.get("op_id") or ""), pid)
            return f"已改名：{name}"
        return "名字没变"

    # -- project_avatar ----------------------------------------------------------------------------------------------------

    def project_avatar(self, state, chat, row, payload) -> str:
        """Change a project lead's avatar from the page (v66, core/avatars.py set_lead_name): shared with Feishu cards."""
        if not projects.enabled():
            raise ValueError("专项功能未开启，无法更换专项头像")
        record = self.owned_project(state, chat, row, "换头像")
        if projects.state_of(record) == projects.CANCELLED:
            raise ValueError("已取消的专项不能更换头像")
        avatar = payload.get("avatar")
        if not isinstance(avatar, str) or avatar not in avatars.POOL:
            raise ValueError("这个头像不在候选里")
        pid = str(record["id"])
        owner_chat = str(record.get("chat_id") or self.runtime.access.owner_space() or "")
        changed, chosen = avatars.set_lead_name(state, owner_chat, pid, avatar)
        if changed:
            self._note_projects(str(row.get("op_id") or ""), pid)
            return "已更换专项头像"
        return f"当前已是这个头像（{chosen}）"

    # -- forget ------------------------------------------------------------------------------------------------------------

    def forget(self, state, chat, row, payload) -> str:
        """One entry of a project's memory voided, as 删 on the project card does it (core/project_memory.py delete: a tombstone the lead's
        pack keeps for 30 days, so it is not noted again)."""
        pid = str(row.get("project_key") or payload.get("project_key") or "")
        entry = str(payload.get("entry_id") or "")
        if not projects.valid_id(pid):
            raise ValueError("没有专项编号")
        record = projects.read_record(state, pid)
        if not record or record.get("chat_id") != chat:
            raise ValueError("这个专项不认识，或不在你的私聊里")
        found = next((each for each in project_memory.live(state, record) if each["id"] == entry), None)
        ref = f"project:{pid}:{entry}"
        was = memstore.find(state, ref) if found is not None else None
        if found is None or not project_memory.delete(state, pid, entry):
            raise ValueError("这条记忆已经不在了")
        memstore.noted(state, was, ref, who="owner", action="void")  # In 记录 as every other change of the memory is.
        return "已作废：" + found["text"][:40]

    # -- stop --------------------------------------------------------------------------------------------------------------

    def stop(self, state, chat, row, payload) -> str:
        """停止 on the page: the topic's task at work (``supplement_target_of``) asked to stop as its card's 停止 does, sent on to its task runner
        when one runs it; then the question it waits on and a launch card not started yet are closed. With ``job_id`` (data contract v71),
        withdraws only that unstarted queued task without stopping the running one. Failed when it has none of these."""
        if payload.get("collab"):
            return self.stop_collab(state, chat, str(payload.get("collab")))
        raw_job = payload.get("job_id")
        if raw_job is not None and str(raw_job).strip():
            return self.cancel_queued_job(state, chat, row, str(raw_job).strip())
        target_job_id = _target_job_id(payload)
        from covey.app import runner_ipc
        topic = str(row.get("topic_key") or "")
        app, ctx = self.topic(state, chat, topic)
        topic_jobs = self.runtime.jobs.topic_jobs(topic, chat)
        if target_job_id is not None:
            target = next((each for each in topic_jobs if int(each.job_id) == target_job_id), None)
            if target is None or getattr(target, "cancelled_before_start", False) or job_stage(target) == "ended":
                other = supplement_target_of(topic_jobs, job_stage)
                if other is not None:
                    raise ValueError(f"那一轮（#{target_job_id}）已经结束，未停止当前任务 #{other.job_id}")
                raise ValueError(f"那一轮（#{target_job_id}）已经结束")
            job = target
        else:
            # The task at work, as a supplement takes it: not the newest of all, which with a message queued behind it
            # took the queued one out and let the task the owner looked at go on.
            job = supplement_target_of(topic_jobs, job_stage)
        waiting = self.asking(state, chat, topic) or any(
            record.get("status") == "waiting_user" for record in topic_job_records(state, topic, chat_id=chat))
        from covey.app.launch.launch import close_open_launches
        from covey.app import model_council
        from covey.core import model_council as core_council
        starts = bool(board_read.launch_card(state, topic, chat))
        has_council = core_council.topic_council_active(state, topic)
        touch = (lambda: self.on_touch(topic)) if self.on_touch is not None else None
        if job is None and not waiting and not starts and not has_council:
            # Only an automatic retry, 到点回来看, or open hand-back collaboration left: stopping the topic settles them.
            collab_part = self.collab
            settled_collab = collab_part.stop_topic(ctx, chat, topic, by="web") if hasattr(collab_part, "stop_topic") else 0
            if project_tools.put_off(self.env, app, ctx, chat):
                return "排着的自动重试和到点回来看已撤掉"
            if settled_collab:
                return "已停止该话题的协助交回"
            raise ValueError("这个话题现在没有在做、排队或等你的任务")
        said = []
        if has_council:
            stopped_c = model_council.stop_topic_councils(state, topic, env=self.env, ctx=ctx, on_update=touch)
            if stopped_c:
                said.append(f"已停止 {stopped_c} 场多模型讨论")
        if job is not None:
            message = PREFIX + str(row.get("op_id"))
            remember_topic_message(state, topic, chat, message)
            stop_ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
            action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(job.job_id), "message_id": job.message_id, "by": "web"}
            click = {"chat_id": chat, "message_id": message, "event_id": f"web-stop-{row.get('op_id')}",
                     "operator_id": self.runtime.access.owner_id(), "action_value": action}
            if runner_ipc.forward_card_action(self.runtime, stop_ctx, click, action):
                said.append(f"已请 #{job.job_id} 停下")
            else:
                app.controls.cancel_reply_job_from_card(stop_ctx, action, chat, message)
                said.append(f"已请 #{job.job_id} 停下")
            # What runs next all the same: the page waits for #N to stop, not for the topic to be idle (Neon review #6, T1130).
            later = sum(1 for each in self.runtime.jobs.topic_jobs(topic, chat) if each is not job and job_stage(each) == "queued"
                        and not getattr(each, "cancelled_before_start", False))
            if later:
                said.append(f"后面还有 {later} 条排着的消息会接着做")
        if waiting:
            from covey.app import binding
            private = chat == self.runtime.access.owner_space()  # A group's cards say who stopped it (data contract v61).
            binding.retire_open_questions(self.env.topics, app, ctx, chat, reason="web_stop" if private else "web_stop_group",
                                          job_status="cancelled", by="web", message=stop_note(state, chat, private))
            said.append("等你的题已收起")
        if starts and close_open_launches(ctx, chat, getattr(self.env, "messenger", None),
                                          stop_note(state, chat, chat == self.runtime.access.owner_space())):
            said.append("没开工的启动卡已收掉")
        # What would wake it later goes with the stop, as the butler's topic_stop and the lead's project_topic_stop take it
        # (app/project/project_tools.py put_off, T990): with it left, the owner's stop on the page was undone by a retry.
        if project_tools.put_off(self.env, app, ctx, chat):
            said.append("排着的自动重试和到点回来看已撤掉")
        collab_part = self.collab
        if hasattr(collab_part, "stop_topic"):
            collab_part.stop_topic(ctx, chat, topic, by="web")
        from covey.app.panels import bg_commands
        from covey.core import topic_repos
        bg_note = bg_commands.remaining_stop_note(
            state, topic, topic_repos.task_dir_of(state, job) if job is not None else None)
        if bg_note:
            said.append(bg_note.rstrip("。"))
        return "；".join(said)

    def cancel_queued_job(self, state, chat, row, raw_job: str) -> str:
        """Withdraw one unstarted queued task ``raw_job`` of the topic (data contract v71), leaving any running task alone."""
        if not raw_job.isdigit() or int(raw_job) <= 0:
            raise ValueError("任务编号不合法")
        job_id = int(raw_job)
        topic = str(row.get("topic_key") or "")
        app, _ = self.topic(state, chat, topic)
        target = next((each for each in self.runtime.jobs.topic_jobs(topic, chat) if int(each.job_id) == job_id), None)
        if target is None:
            disk = next((r for r in topic_job_records(state, topic, chat_id=chat) if str(r.get("job_id") or "") == raw_job), None)
            if disk is not None and disk.get("status") == "cancelled" and disk.get("never_started"):
                return f"排队任务 #{job_id} 已经撤回"
            raise ValueError(f"排队任务 #{job_id} 已开始或已结束，未撤回")
        if getattr(target, "cancelled_before_start", False):
            return f"排队任务 #{job_id} 已经撤回"
        if is_answer_continuation(target):
            raise ValueError("这是问题卡的回答任务，不能按排队消息撤回")
        if job_stage(target) != "queued":
            raise ValueError(f"任务 #{job_id} 已经开始执行，如需停下请点停止")
        message = PREFIX + str(row.get("op_id"))
        remember_topic_message(state, topic, chat, message)
        stop_ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        action = {"kind": JOB_STOP_ACTION_KIND, "job_id": str(target.job_id), "message_id": target.message_id, "by": "web"}
        if not app.controls.cancel_reply_job_from_card(stop_ctx, action, chat, message, queued_only=True):
            raise ValueError(f"任务 #{job_id} 已经开始执行，如需停下请点停止")
        return f"已撤回排队的任务 #{job_id}"

    def queue_edit(self, state, chat, row, payload) -> str:
        """Edit the user words of one unstarted queued task in place (data contract v75), keeping order and attachments."""
        raw_job = str(payload.get("job_id") or "").strip()
        if not raw_job.isdigit() or int(raw_job) <= 0:
            raise ValueError("任务编号不合法")
        if not isinstance(payload.get("text"), str):
            raise ValueError("修改内容要是文字")
        new_words = payload["text"].strip()
        if len(new_words) > SAY_CHARS:
            raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
        job_id = int(raw_job)
        topic = str(row.get("topic_key") or "")
        app, ctx = self.topic(state, chat, topic)
        target = next((each for each in self.runtime.jobs.topic_jobs(topic, chat) if int(each.job_id) == job_id), None)
        if target is None:
            disk = next((r for r in topic_job_records(state, topic, chat_id=chat) if str(r.get("job_id") or "") == raw_job), None)
            if disk is not None and disk.get("status") == "cancelled" and disk.get("never_started"):
                raise ValueError(f"排队任务 #{job_id} 已撤回，无法修改")
            raise ValueError(f"排队任务 #{job_id} 已开始执行或已结束，无法修改")
        if getattr(target, "cancelled_before_start", False):
            raise ValueError(f"排队任务 #{job_id} 已撤回，无法修改")
        if is_answer_continuation(target):
            raise ValueError("这是问题卡的回答任务，不能按排队消息修改")
        if job_stage(target) != "queued":
            raise ValueError(f"任务 #{job_id} 已经开始执行，无法修改")
        lock = getattr(target, "execution_lock", None)
        if lock is None:
            raise ValueError(f"任务 #{job_id} 当前状态不支持原地修改")
        marker = "\n\n用户在任务开始前补充：\n"
        with lock:
            if getattr(target, "cancelled_before_start", False) or (
                    getattr(target, "cancel_event", None) is not None and target.cancel_event.is_set()):
                raise ValueError(f"排队任务 #{job_id} 已撤回，无法修改")
            if getattr(target, "execution_started", False):
                raise ValueError(f"任务 #{job_id} 已经开始执行，无法修改")
            _, extra_block = split_message_words(str(getattr(target, "user_text", "") or ""))
            if not new_words and not extra_block:
                raise ValueError("内容不能为空；如不需要执行请点撤回")
            full_text = "\n\n".join(part for part in (new_words, extra_block) if part)
            old_prompt = str(getattr(target, "prompt_text", "") or "")
            merged_suffix = marker + old_prompt.split(marker, 1)[1] if marker in old_prompt else ""
            base_prompt = full_text if chat == self.runtime.access.owner_space() else self.owner_label(state, chat) + "\n\n" + full_text
            new_prompt = base_prompt + merged_suffix
            target.user_text = full_text
            target.prompt_text = new_prompt
            snapshot = getattr(target, "history_snapshot", None)
            if isinstance(snapshot, list):
                for item in reversed(snapshot):
                    if isinstance(item, dict) and item.get("role") == "user" and item.get("message_id") == target.message_id:
                        item["content"] = full_text
                        item.pop("display_content", None)
                        break
            upsert_job_record(state, target.message_id, user_text=full_text, prompt_text=new_prompt)
            detached.update_queued(state, target)
            history_path = getattr(target, "history_path", None) or (state / "topics" / topic / "history.jsonl")
            update_history_message(Path(history_path), str(target.message_id or ""), full_text)
        cards = getattr(app, "cards", None)
        if cards is not None and callable(getattr(cards, "refresh_queued_request", None)) and getattr(target, "progress", None):
            def _refresh_queued():
                try:
                    cards.refresh_queued_request(ctx, target)
                except Exception as exc:  # noqa: BLE001 - best-effort Feishu card refresh after durable edit
                    self.runtime.log(f"queued card refresh failed job=#{job_id}: {type(exc).__name__}")
            after_ack(_refresh_queued, beside=True)
        return f"已修改排队的任务 #{job_id}"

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
        return self.web_login.send(state, self.runtime.access.feishu_owner_chat(), self.env.profile, payload)

    def recover(self, state, chat, row, payload) -> str:
        """检查并继续 (``action`` continue, and retry: 现在重试), 看原因 (diagnose), 拆小再试 (split) and 停止自动重试 (stop_auto_retry) of
        the task ``job_id`` of the row's topic, as the buttons of its task card do (data contract v33): the same calls
        (app/clicks/task_controls.py retry_topic, which redelivers a saved result or question instead of running the model again when the
        record says so; app/submission.py queue_follow_up; app/clicks/task_controls.py stop_auto_retry), in the context an automatic retry
        runs in (app/turns/auto_retry.py retry_context: a topic's, the butler's or a lead's). Only what the record allows now
        (core/failure.py failure_view's actions; continue and retry also while an automatic retry is pending: it runs at once and
        the scheduled one is dropped, never both), and continue not on a task from before the topic's latest 换配置 (a card's
        click is refused the same way, app/clicks/card_routing.py job_route). Done when something was started or sent, else failed with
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
        # 用备用模型接着做 (the 备用池, app/turns/worker_failover.py), as its card's button does: it runs on the backup's Harness,
        # so the one the turn ran on need not be enabled any more.
        if action == BACKUP:
            return self.recover_backup(state, record, data)
        app = getattr(self.env.topics, "apps", {}).get(record.get("backend"))
        if app is None:
            raise ValueError("这个任务的 Harness 现在不可用")
        try:
            ctx = auto_retry.retry_context(app, record, auto_retry.record_topic(app, record))
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError("这个话题现在读不到，没有执行") from None
        if ctx.topic_id != topic:
            raise ValueError("这个话题现在读不到，没有执行")
        message = RECOVER_PREFIX + str(row.get("op_id"))
        pending_auto, pending_policy = auto_retry.pending(record), policy_retry.pending(record)
        if action == STOP_AUTO_RETRY:
            if not (pending_auto or pending_policy):
                raise ValueError(f"任务 #{job_id} 没有待执行的自动重试")
            app.controls.stop_auto_retry(ctx, chat, int(job_id))
            after = find_job_record(state, record["key"]) or {}
            if pending_policy:
                if after.get("policy_retry_state") != "cancelled":
                    raise ValueError("换模型重试已经开始，没有停下；要停在跑的那一轮，点它的停止")
                return "不换模型重试了；需要时点「拆小再试」或「换个模型」"
            if after.get("auto_retry_state") != "cancelled":
                raise ValueError("自动重试已经开始，没有停下；要停在跑的那一轮，点它的停止")
            return "已停止自动重试；要接着做时点「检查并继续」"
        offered = (failure.failure_view(record) or {}).get("actions") or []
        if action in (failure.CONTINUE, failure.RETRY):
            if record.get("retried_by"):  # 检查并继续 on its card, an automatic retry or another click went first.
                moved = find_job_record(state, str(record["retried_by"])) or {}
                raise ValueError(f"这一轮已经接着做了（任务 #{moved.get('job_id') or '?'}），没有再开一次")
            if not pending_auto and not {failure.CONTINUE, failure.RETRY} & set(offered):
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

    def recover_backup(self, state, record, topic) -> str:
        """``recover``'s 用备用模型接着做: the topic onto the backup model the 备用池 offers on ``record`` (web_turns.failure_of
        ``backup``) and the turn queued there; done says which task, failed why nothing moved."""
        target = pool_rules.offered(state, record)
        if target is None:
            raise ValueError(worker_failover.NO_OFFER)
        why = worker_failover.trouble(self.env.topics, state, record, target)
        if why:
            raise ValueError(f"没有换到备用模型：{worker_failover.TROUBLE.get(why, why)}")
        went, said = worker_failover.go_on(self.env.topics, state, record, target, automatic=False,
                                           reason=failure.failure_code(record), trees=pool_rules.unsaved(topic),
                                           operator_id=str(self.runtime.access.owner_id() or ""))
        if went is None:
            raise ValueError(said)
        return f"{said}（任务 #{went}）"

    # -- tidy --------------------------------------------------------------------------------------------------------------

    def tidy(self, state, chat, row, payload) -> str:
        """整理专项 from the page (app/project/project_tidy.py start): ``scope`` empty for all, else a project id or a word. done with
        已开始整理，进度和结果显示在整理面板上 (the panel follows it, app/project/tidy_web.py), or with how far the one running has got
        (正在整理（12/40））; off, ``failed``."""
        from covey.core import project_proposals

        tidy = getattr(self.env, "tidy", None)
        if tidy is None or not project_proposals.enabled():
            raise ValueError("整理专项关着：这个部署没开它")
        words = tidy.start(origin="web", scope=" ".join(str(payload.get("scope") or "").split())[:40])
        if words not in (project_proposals.STARTED_WORDS, project_proposals.WEB_STARTED_WORDS) \
                and not words.startswith(project_proposals.BUSY_PREFIX):
            raise ValueError(words)
        return words

    def tidy_decide(self, state, chat, row, payload) -> str:
        """好 or 不用 on one suggestion of the 整理专项 panel (data contract v16): ``proposal`` its id, ``choice`` ok or decline, through
        the click of its card (app/project/project_tidy.py web_decide), which is redrawn the same. done says what came of it (已拆出专项「…」),
        failed why nothing was done."""
        from covey.core import project_proposals

        tidy = getattr(self.env, "tidy", None)
        if tidy is None or not project_proposals.enabled():
            raise ValueError("整理专项关着：这个部署没开它")
        choice = str(payload.get("choice") or "")
        if choice not in ("ok", "decline"):
            raise ValueError("choice 只能是 ok 或 decline")
        done, words = tidy.web_decide(str(payload.get("proposal") or "")[:64], choice)
        if not done:
            raise ValueError(words)
        return words

    # -- settings ----------------------------------------------------------------------------------------------------------

    def settings(self, state, chat, row, payload) -> str:
        """One change on the page's 设置 (app/web/web_settings.py ``change``), as the owner app/access.py knows; the card's receipt."""
        return self.web_settings.change(payload, self.runtime.access.is_owner(self.runtime.access.owner_id()),
                                        op_id=str(row.get("op_id") or ""))

    def plugin_op(self, state, chat, row, payload) -> str:
        """Plugin Center operation (v80, app/web/web_plugins.py): owner-only, never bound to a topic or project."""
        if row.get("topic_key"):
            raise ValueError("plugin_op 不带 topic_key 和 project_key")
        if row.get("project_key"):
            raise ValueError("plugin_op 不带 topic_key 和 project_key")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能管理插件")
        message, op_data, should_push = self.web_plugins.execute(payload)
        op_id = str(row.get("op_id") or "")
        if isinstance(op_data, dict):
            self._set_op_data(op_id, op_data)
        if should_push:
            self._note_plugin_push(op_id)
        return message

    # -- note_op (data contract v82) ---------------------------------------------------------------------------------------

    _OVERWRITE_TOKEN_TTL = 600
    _OVERWRITE_TOKEN_MAX = 64

    def _overwrite_token_path(self, state) -> Path:
        return Path(state) / web_sync.FOLDER / "note-overwrite-tokens.json"

    def _issue_overwrite_token(
        self,
        state,
        *,
        scope: str,
        target_key: str,
        doc_token: str,
        safety: feishu_docs.OverwriteSafety,
        now_ts: int,
    ) -> str:
        token = secrets.token_urlsafe(18)
        path = self._overwrite_token_path(state)
        with resource_lock("web-note-tokens", str(path)):
            store = read_for_write(path)
            alive = {
                k: v
                for k, v in store.items()
                if isinstance(v, dict) and float(v.get("expires_at") or 0) > now_ts
            }
            alive[token] = {
                "scope": scope,
                "target_key": target_key,
                "doc_token": doc_token,
                "remote_revision_id": safety.revision_id,
                "remote_content": safety.remote_content,
                "comment_count": safety.comment_count,
                "rich_blocks": list(safety.rich_blocks),
                "issued_at": now_ts,
                "expires_at": now_ts + self._OVERWRITE_TOKEN_TTL,
            }
            if len(alive) > self._OVERWRITE_TOKEN_MAX:
                oldest = sorted(alive, key=lambda k: float(alive[k].get("issued_at") or 0))
                for stale in oldest[: len(alive) - self._OVERWRITE_TOKEN_MAX]:
                    alive.pop(stale, None)
            write_json(path, alive, ensure_ascii=False)
        return token

    def _consume_overwrite_token(
        self,
        state,
        *,
        scope: str,
        target_key: str,
        doc_token: str,
        confirm_token: str,
        now_ts: int,
    ) -> dict:
        clean = str(confirm_token or "").strip()
        if not clean:
            raise ValueError("强制覆盖前必须先完成覆盖安全校验并带上确认令牌，请重新发起覆盖校验")
        path = self._overwrite_token_path(state)
        with resource_lock("web-note-tokens", str(path)):
            store = read_for_write(path)
            alive = {
                k: v
                for k, v in store.items()
                if isinstance(v, dict) and float(v.get("expires_at") or 0) > now_ts
            }
            ticket = alive.get(clean)
            if not isinstance(ticket, dict):
                if len(alive) != len(store):
                    write_json(path, alive, ensure_ascii=False)
                raise ValueError("覆盖确认令牌无效、已使用或已过期，请重新发起覆盖安全校验")
            if (
                ticket.get("scope") != scope
                or ticket.get("target_key") != target_key
                or ticket.get("doc_token") != doc_token
            ):
                raise ValueError("覆盖确认令牌与当前笔记或绑定文档不匹配，请重新执行覆盖安全校验")
            alive.pop(clean, None)
            write_json(path, alive, ensure_ascii=False)
            return ticket

    def _probe_feishu_docs(self) -> feishu_docs.UserDocsProfile:
        bridge_profile = str(getattr(self.env, "profile", "") or "")
        bot_app_id = str(getattr(self.runtime.access, "app_id", "") or "")
        owner_open_id = str(self.runtime.access.owner_id() or "")
        return feishu_docs.probe_user_docs_profile(
            bridge_profile=bridge_profile,
            bot_app_id=bot_app_id,
            owner_open_id=owner_open_id,
        )

    @staticmethod
    def _page_base() -> str:
        """The page's address to link a topic or a project under, '' when there is none or it carries a query or a
        fragment (a path appended to it would land inside them)."""
        page = web_sync.page_url()
        return page.rstrip("/") if page and "?" not in page and "#" not in page else ""

    def _topic_names(self, state, chat, topic: str) -> tuple[str, str, dict]:
        """How a note or an excerpt names ``topic`` of ``chat``: ``(full, short, its project's record when it is a lead
        topic else {})``, short being its T number where it has one. ValueError for a topic not in ``chat`` or a 代答 one."""
        if is_butler_root(topic, chat):
            return "管家对话", "管家对话", {}
        lead = projects.lead_record(state, topic, chat)
        if lead and lead.get("chat_id") == chat:
            name = f"专项「{str(lead.get('name') or lead['id'])}」负责人"
            return name, name, lead
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat:
            raise ValueError("这个话题不认识，或不在你的会话里")
        if data.get("proxy"):
            raise ValueError("代答的话题不在网页工作台上")
        label, title = board_read.topic_label(state, topic)
        return (f"{label} {title}".strip() if label else (title or "话题笔记")), label or title or "话题", {}

    def _note_target(self, state, chat, row, scope: str, action: str) -> tuple[str, str, str, bool]:
        """Validate target ownership/scope for ``note_op`` and return ``(key, source_title, source_url, writable)``.

        A note that may only be looked at takes ``notes.READ_ACTIONS`` alone: a topic of a group the bot has left, and the
        专项总记 and the lead's note of a project that has ended (done or cancelled; one paused is still the owner's to
        work on). Its doc stays the owner's in Feishu, editable there; Covey only stops writing to it, including the title
        a read would otherwise refresh (``writable`` False).
        """
        base = self._page_base()
        writes = action not in notes.READ_ACTIONS
        if scope == "topic":
            if row.get("project_key"):
                raise ValueError("话题笔记不能同时带 project_key")
            topic = str(row.get("topic_key") or "").strip()
            if not TOPIC_ID.fullmatch(topic):
                raise ValueError("没有合法的话题编号")
            shown = self.shown()
            left = bool(shown.get(chat, {}).get("left"))
            if left and writes:
                raise ValueError("机器人已经不在那个群里，这个话题的笔记现在只能查看")
            source_title, _, lead = self._topic_names(state, chat, topic)
            ended = bool(lead) and projects.state_of(lead) not in (projects.ACTIVE, projects.PAUSED)
            if writes and ended:
                raise ValueError(ENDED_NOTE)
            source_url = f"{base}/topics/{quote(topic, safe='')}" if base else ""
            return topic, source_title, source_url, not (left or ended)

        if row.get("topic_key"):
            raise ValueError("专项总记不能同时带 topic_key")
        pid = str(row.get("project_key") or "").strip()
        if not projects.valid_id(pid):
            raise ValueError("没有合法的专项编号")
        record = projects.read_record(state, pid)
        if not record or record.get("chat_id") != chat:
            raise ValueError("这个专项不认识，或不在你的私聊里")
        ended = projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED)
        if writes and ended:
            raise ValueError(ENDED_NOTE)
        source_title = f"专项「{str(record.get('name') or pid)}」"
        source_url = f"{base}/projects/{quote(pid, safe='')}" if base else ""
        return pid, source_title, source_url, not ended

    def note_op(self, state, chat, row, payload) -> str:
        """Sidebar notes (v82, core/notes.py + feishu/docs.py). The Feishu doc a note is bound to is the note: the page
        unbinds it (the doc stays in Feishu), reads its body for the 精读 view and its comments, and appends an excerpt to
        it with a link back. ``save`` and ``doc_sync`` keep serving pages that still edit note.md's own body."""
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能查看或编辑笔记")
        action = str(payload.get("action") or "").strip()
        if action not in notes.ACTIONS:
            raise ValueError("不支持的笔记操作类型")
        scope = str(payload.get("scope") or "").strip()
        if scope not in notes.SCOPES:
            raise ValueError("笔记归属范围只能是 topic 或 project")
        allowed_by_action = {
            "fetch": {"action", "scope"},
            "save": {"action", "scope", "markdown", "base_rev", "force", "unsent_count", "last_sent_at"},
            "doc_create": {"action", "scope", "title", "parent_token", "fallback_bot"},
            "doc_bind": {"action", "scope", "doc_url"},
            "doc_sync": {"action", "scope", "sync_mode", "append_markdown", "confirm_token"},
            "doc_unbind": {"action", "scope", "doc_token"},
            "doc_fetch_view": {"action", "scope"},
            "doc_comments": {"action", "scope"},
            "doc_append_excerpt": {"action", "scope", "excerpt", "source_topic_key", "source_seq"},
        }
        extra = set(payload) - allowed_by_action[action]
        if extra:
            raise ValueError(f"note_op({action}) 不认识 {sorted(extra)[0]}")

        target_key, source_title, source_url, writable = self._note_target(state, chat, row, scope, action)
        op_id = str(row.get("op_id") or "")

        if action == "fetch":
            return self._note_fetch(state, op_id, scope, target_key)
        if action == "save":
            return self._note_save(state, op_id, scope, target_key, payload)
        if action == "doc_create":
            return self._note_doc_create(state, op_id, scope, target_key, payload, source_title, source_url)
        if action == "doc_bind":
            return self._note_doc_bind(state, op_id, scope, target_key, payload)
        if action == "doc_unbind":
            return self._note_doc_unbind(state, op_id, scope, target_key, payload)
        if action == "doc_fetch_view":
            return self._note_doc_view(state, op_id, scope, target_key, writable)
        if action == "doc_comments":
            return self._note_doc_comments(state, op_id, scope, target_key)
        if action == "doc_append_excerpt":
            return self._note_doc_excerpt(state, chat, op_id, scope, target_key, payload)
        return self._note_doc_sync(state, op_id, scope, target_key, payload)

    def _bound_doc(self, state, scope: str, target_key: str
                   ) -> tuple[notes.NoteFeishuMeta, feishu_docs.UserDocsProfile]:
        """The Feishu doc the note is bound to and the lark-cli user profile that reaches it; ValueError when none is bound
        or the user is not logged in (saying the command to log in with)."""
        feishu = notes.read_note(state, scope, target_key).feishu
        if feishu is None:
            raise ValueError("这份笔记还没有关联飞书文档，请先创建或绑定文档")
        probe = self._probe_feishu_docs()
        if not probe.ready:
            hint = probe.hint or feishu_docs.FEISHU_LOGIN_HINT
            raise ValueError(f"{probe.reason or '本机尚未登录飞书用户态'}，请先在本机执行 `{hint}`")
        return feishu, probe

    @staticmethod
    def _doc_wire(feishu: notes.NoteFeishuMeta, revision_id: int | None = None) -> dict:
        """The ``doc`` of a result: the bound doc as the page links it."""
        out = {"url": feishu.doc_url, "token": feishu.doc_token, "title": feishu.doc_title, "mode": "user"}
        if revision_id is not None:
            out["revision_id"] = revision_id
        return out

    def _note_doc_unbind(self, state, op_id: str, scope: str, target_key: str, payload: dict) -> str:
        expected = payload.get("doc_token")
        if expected is not None and not isinstance(expected, str):
            raise ValueError("doc_token 必须是字符串")
        updated, removed = notes.clear_feishu_meta(state, scope, target_key,
                                                   expected_doc_token=(expected or "").strip())
        result = {"action": "doc_unbind", "scope": scope}
        meta = updated.to_meta()
        if meta is not None:
            result["meta"] = meta
        if removed is None:
            self._set_op_data(op_id, result)
            return "这份笔记没有关联飞书文档，不用解绑"
        self._note_patch_target(op_id, scope, target_key)
        self._set_op_data(op_id, {**result, "doc": self._doc_wire(removed)})
        return f"已解除关联：{removed.doc_title or '飞书文档'}（飞书里的文档没动）"

    def _note_doc_view(self, state, op_id: str, scope: str, target_key: str, writable: bool) -> str:
        """The 精读 view of the bound doc. A doc renamed in Feishu after it was bound has its new title stored in the
        binding as it is read (the page and each turn's prompt tail went on naming the old one); a read-only note keeps
        what it has, and a note unbound or rebound meanwhile is not touched (``notes.refresh_feishu_title``)."""
        feishu, probe = self._bound_doc(state, scope, target_key)
        got = feishu_docs.fetch_view(probe.profile, feishu.doc_token, log=self.runtime.log)
        if writable:
            renamed = notes.refresh_feishu_title(state, scope, target_key, expected_doc_token=feishu.doc_token,
                                                 title=got["title"])
            if renamed is not None:
                feishu = renamed
                self._note_patch_target(op_id, scope, target_key)
        view = {"markdown": got["markdown"], "title": got["title"] or feishu.doc_title or "未命名飞书文档",
                "fetched_at": int(time.time())}
        if "revision_id" in got:
            view["revision_id"] = got["revision_id"]
        if got["truncated"]:
            view["truncated"] = True
        self._set_op_data(op_id, {"action": "doc_fetch_view", "scope": scope, "feishu_ready": True,
                                  "doc": self._doc_wire(feishu), "view": view})
        return f"已读取飞书文档：{view['title']}" + ("（文档太长，只取了前一部分）" if got["truncated"] else "")

    def _note_doc_comments(self, state, op_id: str, scope: str, target_key: str) -> str:
        feishu, probe = self._bound_doc(state, scope, target_key)
        listed = feishu_docs.list_comments(probe.profile, feishu.doc_token, log=self.runtime.log)
        comments = {"unresolved": listed["unresolved"], "resolved": listed["resolved"]}
        if listed["truncated"]:
            comments["truncated"] = True
        self._set_op_data(op_id, {"action": "doc_comments", "scope": scope, "feishu_ready": True,
                                  "doc": self._doc_wire(feishu), "comments": comments})
        said = f"已读取飞书评论：未解决 {len(listed['unresolved'])} 条，已解决 {len(listed['resolved'])} 条"
        return said + (f"（评论太多，只读了前 {feishu_docs.COMMENT_PAGES * 100} 条）" if listed["truncated"] else "")

    def _excerpt_source(self, state, chat, scope: str, target_key: str, payload: dict) -> str:
        """The line under an excerpt naming where it came from: ``[<T 号> 第 3 轮](<page>/topics/<key>?seq=3)``, the same words
        unlinked without a page address. The topic is ``source_topic_key`` (the turn's own topic, which a lead's room
        renumbers), else the note's own topic; '' for a 专项总记 given none."""
        topic = payload.get("source_topic_key")
        seq = payload.get("source_seq")
        if topic is not None and (not isinstance(topic, str) or not TOPIC_ID.fullmatch(topic)):
            raise ValueError("source_topic_key 不是合法的话题编号")
        if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or seq < 1):
            raise ValueError("source_seq 必须是正整数")
        topic = topic or (target_key if scope == "topic" else "")
        if not topic:
            if seq is not None:
                raise ValueError("带了 source_seq 就要带 source_topic_key")
            return ""
        _, short, _ = self._topic_names(state, chat, topic)
        words = f"{short} 第 {seq} 轮" if seq else short
        base = self._page_base()
        if not base:
            return words
        link = f"{base}/topics/{quote(topic, safe='')}" + (f"?seq={seq}" if seq else "")
        return "[" + words.replace("[", "\\[").replace("]", "\\]") + f"]({link})"

    def _note_doc_excerpt(self, state, chat, op_id: str, scope: str, target_key: str, payload: dict) -> str:
        """Append an excerpt to the end of the bound doc (``docs +update --command append`` onto its latest revision, as it
        is edited in place) with where it came from. note.md is not touched: the doc is the note. A timeout leaves no mark
        on the note (the error says to look in Feishu before trying again); the next excerpt is not held up by it."""
        excerpt = payload.get("excerpt")
        if not isinstance(excerpt, str) or not excerpt.strip():
            raise ValueError("摘录内容不能为空")
        if len(excerpt.encode("utf-8")) > notes.MAX_BYTES:
            raise ValueError("摘录太长（最多 200 KB）")
        source = self._excerpt_source(state, chat, scope, target_key, payload)
        feishu, probe = self._bound_doc(state, scope, target_key)
        chunk = excerpt.strip() + (f"\n\n来源：{source}" if source else "")
        res = feishu_docs.append_doc(probe.profile, feishu.doc_token, chunk, log=self.runtime.log)
        self._set_op_data(op_id, {"action": "doc_append_excerpt", "scope": scope, "feishu_ready": True,
                                  "doc": self._doc_wire(feishu, res.get("revision_id"))})
        return f"已追加到飞书文档：{feishu.doc_title or '笔记'}"

    def _note_fetch(self, state, op_id: str, scope: str, target_key: str) -> str:
        doc = notes.read_note(state, scope, target_key)
        probe = self._probe_feishu_docs()
        result = {
            "action": "fetch",
            "scope": scope,
            "markdown": doc.markdown,
            "feishu_ready": probe.ready,
        }
        meta = doc.to_meta()
        if meta is not None:
            result["meta"] = meta
        if not probe.ready:
            result["feishu_hint"] = probe.hint or feishu_docs.FEISHU_LOGIN_HINT
        self._set_op_data(op_id, result)
        return "已读取笔记"

    def _note_save(self, state, op_id: str, scope: str, target_key: str, payload: dict) -> str:
        markdown = payload.get("markdown")
        if not isinstance(markdown, str):
            raise ValueError("笔记内容必须是文本")
        base_rev = payload.get("base_rev")
        if base_rev is not None and not isinstance(base_rev, str):
            raise ValueError("base_rev 必须是字符串")
        force = payload.get("force") is True
        raw_unsent = payload.get("unsent_count")
        unsent_count = None
        if raw_unsent is not None:
            if isinstance(raw_unsent, bool) or not isinstance(raw_unsent, int) or raw_unsent < 0:
                raise ValueError("unsent_count 必须是非负整数")
            unsent_count = raw_unsent
        raw_sent_at = payload.get("last_sent_at")
        last_sent_at = None
        if raw_sent_at is not None:
            if isinstance(raw_sent_at, bool) or not isinstance(raw_sent_at, int) or raw_sent_at < 0:
                raise ValueError("last_sent_at 必须是非负整数")
            last_sent_at = raw_sent_at
        try:
            updated, backup_path = notes.write_note(
                state,
                scope,
                target_key,
                markdown,
                base_rev=base_rev,
                force=force,
                unsent_count=unsent_count,
                last_sent_at=last_sent_at,
            )
        except notes.NoteConflict as exc:
            current = exc.current
            result = {
                "action": "save",
                "scope": scope,
                "markdown": current.markdown,
                "conflict": {
                    "kind": "local_rev_mismatch",
                    "remote_rev": current.rev,
                    "message": str(exc),
                },
            }
            meta = current.to_meta()
            if meta is not None:
                result["meta"] = meta
            self._set_op_data(op_id, result)
            return str(exc)

        self._note_patch_target(op_id, scope, target_key)
        result = {"action": "save", "scope": scope}
        meta = updated.to_meta()
        if meta is not None:
            result["meta"] = meta
        self._set_op_data(op_id, result)
        return "已强制覆盖保存笔记（已保留本地备份）" if backup_path is not None else "已保存笔记"

    def _note_doc_create(
        self,
        state,
        op_id: str,
        scope: str,
        target_key: str,
        payload: dict,
        source_title: str,
        source_url: str,
    ) -> str:
        raw_title = payload.get("title")
        if raw_title is not None and not isinstance(raw_title, str):
            raise ValueError("文档标题必须是文本")
        clean_title = " ".join(str(raw_title or "").split())
        if len(clean_title) > notes.TITLE_MAX_CHARS:
            raise ValueError(f"文档标题最多 {notes.TITLE_MAX_CHARS} 字")
        title = clean_title or f"{source_title} · 精读笔记"
        parent_token = str(payload.get("parent_token") or "").strip()
        fallback_bot = payload.get("fallback_bot") is True

        doc = notes.read_note(state, scope, target_key)
        if doc.decode_error:
            # Refused before Feishu is asked: notes.update_feishu_meta would refuse to bind afterwards, leaving an empty
            # document behind in Feishu (or, for the bot copy, an "empty note" error that hides the real cause).
            raise ValueError("笔记文件编码异常，不能创建飞书文档；请先备份原文件并重置")
        probe = self._probe_feishu_docs()
        if doc.feishu is not None and not fallback_bot:
            existing = doc.feishu
            doc_out = {
                "url": existing.doc_url,
                "token": existing.doc_token,
                "title": existing.doc_title or title,
                "mode": "user",
            }
            if existing.last_revision_id is not None:
                doc_out["revision_id"] = existing.last_revision_id
            self._set_op_data(
                op_id,
                {
                    "action": "doc_create",
                    "scope": scope,
                    "meta": doc.to_meta(),
                    "feishu_ready": probe.ready,
                    "doc": doc_out,
                },
            )
            return f"已关联现有飞书文档，未重复创建：{doc_out['title']}"

        if probe.ready:
            snap_items, snap_prefix, snap_lines = notes.feishu_sync_snapshot(doc.markdown)
            created = feishu_docs.create_doc(
                probe.profile,
                title,
                doc.markdown,
                parent_token=parent_token,
                source_title=source_title,
                source_url=source_url,
                log=self.runtime.log,
            )
            now_ts = int(time.time())
            feishu_meta = notes.NoteFeishuMeta(
                doc_token=created["token"],
                doc_url=created["url"],
                doc_type="docx",
                doc_title=created["title"],
                last_revision_id=created.get("revision_id"),
                synced_at=now_ts,
                synced_cursor_line=snap_lines,
                last_local_sha256=doc.rev,
                synced_items=snap_items,
                synced_prefix_sha256=snap_prefix,
                append_uncertain=False,
            )
            notes.update_feishu_meta(state, scope, target_key, feishu_meta, now=now_ts)
            updated = notes.commit_feishu_sync(
                state,
                scope,
                target_key,
                expected_doc_token=created["token"],
                last_revision_id=created.get("revision_id"),
                synced_at=now_ts,
                synced_items=snap_items,
                synced_prefix_sha256=snap_prefix,
                synced_local_rev=doc.rev,
                synced_cursor_line=snap_lines,
            )
            self._note_patch_target(op_id, scope, target_key)
            doc_out = {
                "url": created["url"],
                "token": created["token"],
                "title": created["title"],
                "mode": "user",
            }
            if created.get("revision_id") is not None:
                doc_out["revision_id"] = created["revision_id"]
            self._set_op_data(
                op_id,
                {
                    "action": "doc_create",
                    "scope": scope,
                    "meta": updated.to_meta(),
                    "feishu_ready": True,
                    "doc": doc_out,
                },
            )
            return f"已创建并关联飞书文档：{created['title']}"

        if fallback_bot:
            if not self.runtime.access.channel_enabled("feishu"):
                raise ValueError("当前未启用飞书通道，无法导出机器人副本")
            body = doc.markdown.strip()
            if not body:
                raise ValueError("笔记内容为空，无法导出机器人副本")
            header_parts = [p for p in (source_title, f"[在 Covey 工作台打开]({source_url})" if source_url else "") if p]
            export_md = (f"> 来源：{' · '.join(header_parts)}\n\n" if header_parts else "") + body
            try:
                exported = reply_docs.export_markdown_doc(
                    state,
                    getattr(self.env, "profile", ""),
                    export_md,
                    title=title,
                    log=self.runtime.log,
                    folder_name="Covey 精读笔记副本",
                    owner=(self.runtime.access.owner_id(), self.runtime.access.feishu_owner_chat()),
                )
            except DriveError as exc:
                if "docs:document:import" in str(exc):
                    raise ValueError(feishu_docs.BOT_IMPORT_SCOPE_HINT) from exc
                raise
            self._set_op_data(
                op_id,
                {
                    "action": "doc_create",
                    "scope": scope,
                    "feishu_ready": False,
                    "feishu_hint": probe.hint or feishu_docs.FEISHU_LOGIN_HINT,
                    "doc": {
                        "url": exported["url"],
                        "token": exported["token"],
                        "title": exported["title"],
                        "mode": "bot_copy",
                    },
                },
            )
            return f"已导出机器人共享副本：{exported['title']}"

        hint = probe.hint or feishu_docs.FEISHU_LOGIN_HINT
        reason = probe.reason or "本机尚未登录飞书用户态"
        raise ValueError(f"{reason}，请先在本机执行 `{hint}`，或选择单次导出机器人副本")

    def _note_doc_bind(self, state, op_id: str, scope: str, target_key: str, payload: dict) -> str:
        doc_url = str(payload.get("doc_url") or "").strip()
        feishu_docs.parse_doc_url(doc_url)
        probe = self._probe_feishu_docs()
        if not probe.ready:
            hint = probe.hint or feishu_docs.FEISHU_LOGIN_HINT
            reason = probe.reason or "本机尚未登录飞书用户态"
            raise ValueError(f"{reason}，请先在本机执行 `{hint}`")
        info = feishu_docs.inspect_doc(probe.profile, doc_url, log=self.runtime.log)
        now_ts = int(time.time())
        feishu_meta = notes.NoteFeishuMeta(
            doc_token=info["token"],
            doc_url=info["url"],
            doc_type=info["doc_type"],
            doc_title=info["title"],
            last_revision_id=info.get("revision_id"),
            synced_at=now_ts,
            synced_cursor_line=0,
            last_local_sha256="",
        )
        updated = notes.update_feishu_meta(state, scope, target_key, feishu_meta, now=now_ts)
        self._note_patch_target(op_id, scope, target_key)
        doc_out = {
            "url": info["url"],
            "token": info["token"],
            "title": info["title"],
            "mode": "user",
        }
        if info.get("revision_id") is not None:
            doc_out["revision_id"] = info["revision_id"]
        self._set_op_data(
            op_id,
            {
                "action": "doc_bind",
                "scope": scope,
                "meta": updated.to_meta(),
                "feishu_ready": True,
                "doc": doc_out,
            },
        )
        return f"已关联飞书文档：{info['title']}"

    def _note_doc_sync(self, state, op_id: str, scope: str, target_key: str, payload: dict) -> str:
        sync_mode = str(payload.get("sync_mode") or "append").strip()
        if sync_mode not in notes.SYNC_MODES:
            raise ValueError("sync_mode 只能是 append、overwrite_check 或 overwrite_force")
        doc = notes.read_note(state, scope, target_key)
        if doc.feishu is None:
            raise ValueError("这份笔记还没有关联飞书文档，请先创建或绑定文档")
        probe = self._probe_feishu_docs()
        if not probe.ready:
            hint = probe.hint or feishu_docs.FEISHU_LOGIN_HINT
            reason = probe.reason or "本机尚未登录飞书用户态"
            raise ValueError(f"{reason}，请先在本机执行 `{hint}`")

        feishu = doc.feishu
        if sync_mode == "append":
            if feishu.append_uncertain:
                raise ValueError(
                    "上一次追加飞书文档超时、结果不确定；为避免重复写入，请先在飞书文档确认内容，再改用全量覆盖同步校验对齐"
                )
            raw_append = payload.get("append_markdown")
            if raw_append is not None and not isinstance(raw_append, str):
                raise ValueError("append_markdown 必须是文本")
            explicit_chunk = isinstance(raw_append, str) and bool(raw_append.strip())
            if explicit_chunk:
                if len(raw_append.encode("utf-8")) > notes.MAX_BYTES:
                    raise ValueError("追加内容太长（最多 200 KB）")
                chunk = raw_append.strip()
                snap_items, snap_prefix, next_cursor = notes.feishu_sync_snapshot(doc.markdown)
            else:
                delta_info = notes.compute_feishu_delta(doc.markdown, feishu)
                if delta_info.diverged:
                    raise ValueError(
                        "本地笔记已同步部分有改动，与飞书文档已分叉，不能安全追加；请改用全量覆盖同步先做安全校验"
                    )
                chunk = delta_info.delta
                snap_items = delta_info.synced_items
                snap_prefix = delta_info.synced_prefix_sha256
                next_cursor = delta_info.next_cursor_line
            if not chunk:
                self._set_op_data(
                    op_id,
                    {
                        "action": "doc_sync",
                        "scope": scope,
                        "meta": doc.to_meta(),
                        "doc": {
                            "url": feishu.doc_url,
                            "token": feishu.doc_token,
                            "title": feishu.doc_title,
                            "mode": "user",
                            **({"revision_id": feishu.last_revision_id} if feishu.last_revision_id is not None else {}),
                        },
                    },
                )
                return "没有需要追加的新笔记内容"
            try:
                res = feishu_docs.append_doc(
                    probe.profile,
                    feishu.doc_token,
                    chunk,
                    revision_id=feishu.last_revision_id,
                    log=self.runtime.log,
                )
            except feishu_docs.DocsError as exc:
                if exc.uncertain:
                    notes.update_feishu_meta(
                        state,
                        scope,
                        target_key,
                        dataclasses.replace(feishu, append_uncertain=True),
                    )
                raise
            now_ts = int(time.time())
            next_rev = res["revision_id"] if res.get("revision_id") is not None else feishu.last_revision_id
            updated = notes.commit_feishu_sync(
                state,
                scope,
                target_key,
                expected_doc_token=feishu.doc_token,
                last_revision_id=next_rev,
                synced_at=now_ts,
                synced_items=snap_items,
                synced_prefix_sha256=snap_prefix,
                synced_local_rev=doc.rev,
                synced_cursor_line=next_cursor,
            )
            self._note_patch_target(op_id, scope, target_key)
            doc_out = {"url": feishu.doc_url, "token": feishu.doc_token, "title": feishu.doc_title, "mode": "user"}
            if next_rev is not None:
                doc_out["revision_id"] = next_rev
            self._set_op_data(op_id, {"action": "doc_sync", "scope": scope, "meta": updated.to_meta(), "doc": doc_out})
            return "已安全追加新笔记到飞书文档"

        now_ts = int(time.time())
        remote_content = ""
        remote_comments = 0
        remote_rich: tuple[str, ...] = ()
        if sync_mode == "overwrite_check":
            safety = feishu_docs.check_overwrite_safety(
                probe.profile,
                feishu.doc_token,
                expected_revision_id=feishu.last_revision_id,
                log=self.runtime.log,
            )
            if not safety.safe:
                confirm_token = self._issue_overwrite_token(
                    state,
                    scope=scope,
                    target_key=target_key,
                    doc_token=feishu.doc_token,
                    safety=safety,
                    now_ts=now_ts,
                )
                conflict = {
                    "kind": safety.conflict_kind,
                    "message": safety.message,
                    "confirm_token": confirm_token,
                }
                if safety.revision_id is not None:
                    conflict["remote_rev"] = safety.revision_id
                if safety.comment_count > 0:
                    conflict["comment_count"] = safety.comment_count
                if safety.rich_blocks:
                    conflict["rich_blocks"] = list(safety.rich_blocks)
                self._set_op_data(
                    op_id,
                    {
                        "action": "doc_sync",
                        "scope": scope,
                        "markdown": doc.markdown,
                        "meta": doc.to_meta(),
                        "conflict": conflict,
                    },
                )
                return safety.message
            target_rev = safety.revision_id
            remote_content = safety.remote_content
        else:
            raw_token = payload.get("confirm_token")
            if raw_token is not None and not isinstance(raw_token, str):
                raise ValueError("confirm_token 必须是字符串")
            ticket = self._consume_overwrite_token(
                state,
                scope=scope,
                target_key=target_key,
                doc_token=feishu.doc_token,
                confirm_token=str(raw_token or ""),
                now_ts=now_ts,
            )
            raw_rev = ticket.get("remote_revision_id")
            target_rev = raw_rev if isinstance(raw_rev, int) and not isinstance(raw_rev, bool) else None
            remote_content = str(ticket.get("remote_content") or "")
            raw_cc = ticket.get("comment_count")
            remote_comments = raw_cc if isinstance(raw_cc, int) and not isinstance(raw_cc, bool) else 0
            raw_rb = ticket.get("rich_blocks")
            remote_rich = tuple(str(x) for x in raw_rb if str(x)) if isinstance(raw_rb, list) else ()

        notes.backup_note(state, scope, target_key, now=now_ts)
        notes.backup_remote_doc(
            state,
            scope,
            target_key,
            doc_token=feishu.doc_token,
            revision_id=target_rev,
            content=remote_content,
            comment_count=remote_comments,
            rich_blocks=remote_rich,
            now=now_ts,
        )
        snap_items, snap_prefix, snap_lines = notes.feishu_sync_snapshot(doc.markdown)
        res = feishu_docs.overwrite_doc(
            probe.profile,
            feishu.doc_token,
            doc.markdown,
            revision_id=target_rev,
            log=self.runtime.log,
        )
        done_ts = int(time.time())
        next_rev = res["revision_id"] if res.get("revision_id") is not None else target_rev
        updated = notes.commit_feishu_sync(
            state,
            scope,
            target_key,
            expected_doc_token=feishu.doc_token,
            last_revision_id=next_rev,
            synced_at=done_ts,
            synced_items=snap_items,
            synced_prefix_sha256=snap_prefix,
            synced_local_rev=doc.rev,
            synced_cursor_line=snap_lines,
        )
        self._note_patch_target(op_id, scope, target_key)
        doc_out = {"url": feishu.doc_url, "token": feishu.doc_token, "title": feishu.doc_title, "mode": "user"}
        if next_rev is not None:
            doc_out["revision_id"] = next_rev
        self._set_op_data(op_id, {"action": "doc_sync", "scope": scope, "meta": updated.to_meta(), "doc": doc_out})
        if sync_mode == "overwrite_force":
            return "已强制覆盖同步到飞书文档（已备份远端快照与本地笔记）"
        return "校验通过，已将笔记覆盖同步到飞书文档（已备份远端快照与本地笔记）"

    # -- reopen ------------------------------------------------------------------------------------------------------------

    # -- 专项的收尾、停止 (data contract v34) -------------------------------------------------------------------------------

    def owned_project(self, state, chat, row, what) -> dict:
        """The record of the row's project, the owner's (app/access.py is_owner) and in his chat; ValueError says why not."""
        pid = str(row.get("project_key") or "")
        if not projects.valid_id(pid):
            raise ValueError("没有专项编号")
        record = projects.read_record(state, pid)
        if not record or record.get("chat_id") != chat:
            raise ValueError("这个专项不认识，或不在你的私聊里")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError(f"只有机器人的使用者能{what}专项")
        return record

    def project_stop(self, state, chat, row, payload) -> str:
        """停止 of a project from the page: what 停止专项 on its 专项卡 does to one that is on (``ACTIVE``: app/project/project_clicks.py
        stop_project) and what 停 on its pause card does to one a guard paused and put to the owner (``project_loop.answer_pause``):
        停住 as the owner's stop, the lead's and the member topics' queued and running tasks asked to stop (stop source ``project``,
        the owner's own, as on the card: his 继续 lets the lead hand them work again, app/project/project_tools.py owner_held). Any other
        state, or the pause card's choice made already, says why and does nothing."""
        record = self.owned_project(state, chat, row, "停止")
        pid, name = str(record["id"]), str(record.get("name") or "专项")[:30]
        ask = record.get("pause_ask") if isinstance(record.get("pause_ask"), dict) else None
        if record.get("state") == projects.ACTIVE:
            try:
                projects.set_state(state, pid, projects.PAUSED, projects.OWNER_STOP)
            except ValueError:  # The lead, a guard or a click moved it first.
                raise ValueError(f"专项「{name}」刚变了状态，没有停：刷新后再看") from None
        elif record.get("state") == projects.PAUSED and ask is not None and not ask.get("choice"):
            outcome = project_loop.answer_pause(state, pid, "stop")
            if outcome != "ok":
                raise ValueError(project_clicks.ASK_REFUSED[outcome].format(name=name))
        else:
            raise ValueError(f"专项「{name}」已经是{'做完' if record.get('state') == projects.DONE else '停住'}的，没有要停的")
        lead, stopped = str(record.get("lead_topic_id") or ""), 0
        try:
            app, ctx = self.topic(state, chat, lead)
            stopped = project_clicks.stop_tasks(app.controls, ctx, [lead, *(record.get("threads") or ())], chat,
                                                PREFIX + str(row.get("op_id") or ""), by="project")
        except ValueError:  # No lead topic to stop from (gone): the project is 停住 all the same.
            pass
        self._note_projects(str(row.get("op_id") or ""), pid)
        return f"已停止专项「{name}」，{stopped} 个任务正在停。要接着做，点「继续」"

    def project_finish(self, state, chat, row, payload) -> str:
        """收尾 of a project from the page: the owner's choice of 收尾 its lead acts on, as on the pause card (``answer_pause`` and the
        lead's ``owner_choice`` receipt, ``pause_receipt``) when a guard's pause was put to him, else the same receipt in words
        of his own choosing on a project that is on (the lead sums up and calls project_finish). The lead's own gates go first
        and refuse with their reason, nothing done: a member topic running or waiting for the owner (app/project/project_lead.py
        live_members), the 目标检查表 or 协作 gaps not dealt with (app/project/project_tools.py checklist_gate)."""
        record = self.owned_project(state, chat, row, "收尾")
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
            projects.update(state, pid, project_loop.owner_spoke)  # His word: on again if it was folded or stopped.
            project_lead.add_receipt(state, pid, "owner_choice",
                                     WEB_FINISH + (project_loop.CHOICE_CHECKLIST if turn_source.enabled() else ""))
        self._note_projects(str(row.get("op_id") or ""), pid)  # A folded or stopped one is on again (owner_spoke).
        return f"已请负责人收尾专项「{name}」：它会总结做完了什么、还有什么没做完，再结束这个专项"

    # -- 记忆的「不对」 (data contract v34) ------------------------------------------------------------------------------------

    def memory_undo(self, state, chat, row, payload) -> str:
        """不对 on a "记下了" line of a turn on the page: what the line's 不对 on its answer card does (app/memory/memory_collect.py
        take_back, the card's lines redrawn); a line taken back already says so, done."""
        topic = str(row.get("topic_key") or "")
        job_id, entry_id = str(payload.get("job_id") or "").strip(), str(payload.get("entry_id") or "").strip()
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if not job_id.isdigit() or not entry_id:
            raise ValueError("没有任务编号或记忆编号")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能撤销记忆")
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

        def redraw():  # Its answer card's lines, once the page has its done: a Feishu write is no part of the undo (T1083).
            try:
                memory_collect.show(ctx, app.controls.messenger, record, notes, self.runtime.log)
            except Exception as exc:  # noqa: BLE001 - taken back all the same; the card's lines follow on its next redraw
                self.runtime.log(f"web memory_undo card not redrawn: {type(exc).__name__}")
        after_ack(redraw, beside=True)
        return "已撤销：" + " ".join(str(note.get("text") or "").split())[:40]

    def upgrade(self, state, chat, row, payload) -> str:
        """``upgrade`` (v39, docs/web.md 版本与更新): ``check`` looks for a newer version now, ``run`` starts the upgrade in a process of
        its own (app/panels/self_upgrade.py). Only with an upgrader set up; never with a topic or a project."""
        if row.get("topic_key") or row.get("project_key"):
            raise ValueError("upgrade 不带话题和专项")
        action = str(payload.get("action") or "")
        if action not in ("check", "run"):
            raise ValueError("upgrade 的 action 只能是 check 或 run")
        upgrader = self.self_upgrade
        if upgrader is None or not upgrader.on():
            raise ValueError("当前环境未配置网页更新，请在终端按文档升级")
        if action == "run":
            return upgrader.start(row.get("op_id") or "")
        # The check fetches repositories in a single deduplicated background thread; concurrent clicks see 正在检查更新.
        if not upgrader.trigger_check(getattr(self, "checked", None)):
            return "正在检查更新"
        return "已开始检查更新"

    def quota_refresh(self, state, chat, row, payload) -> str:
        """``quota_refresh`` (v42, docs/web.md 账号与额度): read every quota source and ask agy's /usage of every account now, in a
        thread of its own; one in COOLDOWN (inside it the page gets the snapshots as they are and is told it just did). Only the
        owner; never with a topic or a project, and only with a source to read."""
        if row.get("topic_key") or row.get("project_key"):
            raise ValueError("quota_refresh 不带话题和专项")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能刷新额度")
        if not quota_watch.wanted():
            raise ValueError("未配置可用的额度来源")
        refresher = self.quota_refresher
        if refresher is None:
            raise ValueError("服务尚未初始化状态目录")
        return refresher.ask()

    def memory_edit(self, state, chat, row, payload) -> str:
        """The page's memory, the owner's only (``v`` 43, data contracts v43/v45): one of the 16 actions through core/memstore.py (``batch``: the 记忆画布's changes at once, one undo token)
        (app/web/web_memory.py edit_v43), the operation's id the change's undo token (the receipt says so in the log the page reads).
        An older page's 记忆 tab (v37, no ``v``) is refused: it only read since T908 M3b."""
        if not web_memory.enabled():
            raise ValueError("记忆功能未开启")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能改记忆")
        if payload.get("v") != web_memory.V43:
            raise ValueError("这个页面版本太旧，刷新网页后到「记忆」里改")
        settings = getattr(self, "web_settings", None)
        try:
            home = settings.home_of(settings.context()) if settings is not None else None
        except (ValueError, AttributeError, TypeError):
            home = None  # No home: an AGENTS.md 建议 is not written (core/memory_review.py says why).
        proof = memory_proof.by_click(self.runtime.access, self.runtime.access.owner_id(), "web")
        try:
            done = web_memory.edit_v43(state, payload, token=web_memory.token_of(row.get("op_id")), op_id=str(row.get("op_id") or ""),
                                       home=home, proof=proof)
        except home_files.Conflict:
            if settings is not None:
                settings.home_moved()  # The page gets the disk's AGENTS.md (the home_files item) and previews again.
            raise
        if done.get("home") and settings is not None:
            settings.home_moved()  # An AGENTS.md 建议 written into AGENTS.md, or put back: the home block and home_files again.
        if done["undo_token"]:
            self.runtime.log(f"web memory_edit {payload.get('action')} refs={len(done['refs'])} token={done['undo_token']}")
        return done["message"]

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
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能取消定时回看")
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

    # -- 长命令的「停掉」 (data contract v77) ---------------------------------------------------------------------------------

    def bg_stop(self, state, chat, row, payload) -> str:
        """停掉 on a topic's managed 长命令 (app/panels/bg_commands.py stop_command): runs 4-point ownership
        verification and stops the command process group, refusing external ``watch`` processes."""
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if set(payload) - {"bg_id"}:
            raise ValueError("bg_stop 只有 bg_id")
        bg_id = str(payload.get("bg_id") or "").strip()
        if not bg.valid_id(bg_id):
            raise ValueError("长命令编号不合法")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能停掉长命令")
        owner = self.runtime.access.owner_space()
        if not owner or chat != owner:
            raise ValueError("只有用户私聊里的话题能停掉长命令")
        self.topic(state, chat, topic)
        result = bg_commands.stop_command(state, topic, bg_id, log=self.runtime.log)
        if not result.ok:
            raise ValueError(result.message or "无法停掉这条长命令")
        self.runtime.log(f"bg command stopped from the page topic={topic[-8:]} id={bg_id}")
        return result.message or "已停掉"

    # -- 网页签 (data contract v94) ---------------------------------------------------------------------------------------------

    def browser_op(self, state, chat, row, payload) -> str:
        """The 网页签's operation on a topic's page of the 常驻浏览器 (app/web/web_browser.py WebBrowser ``op``): watch it (看进度),
        take it over, give it back with a note, answer what it asks, send clicks, keys and whole text."""
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if row.get("project_key"):
            raise ValueError("browser_op 不带专项编号")
        if self.browser is None:
            raise ValueError("这个 Covey 没有网页签")
        self.topic(state, chat, topic)
        return self.browser.op(topic, payload)

    # -- 代发草稿的网页确认 (data contract v79) ------------------------------------------------------------------------------

    def owner_send_act(self, state, chat, row, payload) -> str:
        """Confirm, edit & send, drop, pick recipient, or ask about a 代发 draft from the web workbench."""
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        if row.get("project_key"):
            raise ValueError("owner_send_act 不带专项编号")
        extra = set(payload) - {"draft_id", "action", "text", "digest", "pick", "words"}
        if extra:
            raise ValueError(f"owner_send_act 不认识 {sorted(extra)[0]}")
        is_owner = self.runtime.access.is_owner(self.runtime.access.owner_id()) is True
        if not is_owner:
            raise ValueError("只有机器人的使用者能操作代发草稿")
        _, ctx = self.topic(state, chat, topic)
        sender = getattr(self.env, "owner_send", None)
        if sender is None:
            raise ValueError("当前服务未启用代发功能")
        draft_id = str(payload.get("draft_id") or "").strip()
        action = str(payload.get("action") or "").strip()
        ok, message = sender.web_act(
            ctx,
            draft_id,
            action,
            payload,
            owner=is_owner,
            operator_id=self.runtime.access.owner_id(),
            op_id=str(row.get("op_id") or ""),
            chat_id=chat,
        )
        if not ok:
            raise ValueError(message or "代发操作没有执行")
        self.runtime.log(f"owner send acted from the page topic={topic[-8:]} action={action} draft={draft_id[:8]}")
        return message or "已执行"

    def schedule_owner(self, row, kind) -> None:
        if row.get("topic_key") or row.get("project_key"):
            raise ValueError(f"{kind} 不带话题和专项")
        if self.runtime.access.is_owner(self.runtime.access.owner_id()) is not True:
            raise ValueError("只有机器人的使用者能改周期任务")

    def schedule_save(self, state, chat, row, payload) -> str:
        """``schedule_save`` (v48): a 周期任务 set (no ``id``) or changed (app/panels/schedules.py save); the item is pushed before the ack."""
        self.schedule_owner(row, "schedule_save")
        said = schedules.save(state, chat, payload, by="web")
        self.runtime.log(f"schedule saved from the page id={str(payload.get('id') or 'new')[:8]}")
        return said

    def schedule_remove(self, state, chat, row, payload) -> str:
        """``schedule_remove`` (v48): a 周期任务 removed (app/panels/schedules.py remove); gone already is done too."""
        self.schedule_owner(row, "schedule_remove")
        if set(payload) - {"id"}:
            raise ValueError("schedule_remove 只有 id")
        said = schedules.remove(state, chat, payload.get("id"))
        self.runtime.log(f"schedule removed from the page id={str(payload.get('id'))[:8]}")
        return said

    def reopen(self, state, chat, row, payload) -> str:
        """重新打开 of a project that is done, and 继续 of one a guard or the owner stopped (``projects.RESUMABLE``): on again.
        The project's item goes up with the ack (``_note_projects``): the page swaps its read-only bar for the input box as it
        sees done, not a full minute later at the next pass."""
        pid = str(row.get("project_key") or "")
        if not projects.valid_id(pid):
            raise ValueError("没有专项编号")
        record = projects.read_record(state, pid)
        if not record or record.get("chat_id") != chat:
            raise ValueError("这个专项不认识，或不在你的私聊里")
        if record.get("state") == projects.CANCELLED:
            raise ValueError("这个专项已经取消，不能重开")
        if record.get("state") == projects.ACTIVE:
            return "这个专项已经在做了"
        if record.get("state") == projects.DONE:
            projects.update(state, pid, project_loop.owner_spoke)
            avatars.reopen_lead(state, str(record.get("chat_id") or chat), pid)
            self._note_projects(str(row.get("op_id") or ""), pid)
            return "已重新打开，负责人等你的新要求"
        if record.get("state_reason") not in projects.RESUMABLE:
            raise ValueError("这个专项现在的停住原因不能由网页重开，请在飞书里处理"
                             if self.runtime.access.feishu_deliverable(chat)
                             else "这个专项现在的停住原因不能直接重开，请先查看停住说明")
        projects.update(state, pid, project_loop.reopen)
        self._note_projects(str(row.get("op_id") or ""), pid)
        return "已重新展开"

    def end(self, state, chat, row, payload) -> str:
        """终结 on the page's 看板: stops active jobs/councils, cancels pending auto retries, and marks topic ended."""
        from covey.app.panels.overview import dismissable
        from covey.app.panels.pins import dismiss
        from covey.core import model_council as core_council, web_ended
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        data = read_object(topic_file(state, topic))
        if not data or data.get("chat_id") != chat or data.get("retired"):
            raise ValueError("这个话题不认识，或不在你的私聊里，或已经结束")
        if is_butler_root(topic, chat):
            raise ValueError("管家的对话不能终结")
        done = []
        has_jobs = bool(self.runtime.jobs.topic_jobs(topic, chat))
        has_council = core_council.topic_council_active(state, topic)
        if has_jobs or has_council:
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

    def project_pin(self, state, chat, row, payload) -> str:
        """置顶专项 on the page: pins or unpins the owner's project."""
        record = self.owned_project(state, chat, row, "置顶")
        pinned = payload.get("pinned")
        if not isinstance(pinned, bool):
            raise ValueError("置顶还是取消置顶没说清")
        pid = str(record["id"])
        _, changed = projects.set_pin(state, pid, pinned, at=payload.get("at"))
        self._note_projects(str(row.get("op_id") or ""), pid)
        if pinned:
            return "已置顶专项" if changed else "这个专项已经置顶了"
        return "已取消置顶专项" if changed else "这个专项本来就没置顶"

    def project_lane(self, state, chat, row, payload) -> str:
        """切换专项主线/副线 on the page: ``payload.lane`` sets ``'main'`` or ``'side'`` and syncs member topics."""
        from covey.app import lane_routing
        from covey.core import lanes

        if not lanes.enabled():
            raise ValueError("主线/副线白天免打扰未开启（COVEY_SIDE_QUIET）")
        record = self.owned_project(state, chat, row, "切换主线/副线")
        wanted = lanes.normalize(payload.get("lane"))
        if not wanted:
            raise ValueError("主线还是副线没说清（仅支持 main 或 side）")
        pid = str(record["id"])
        saved, changed = projects.set_lane(state, pid, wanted)
        lane_routing.sync_project_topics_lane(state, saved, wanted)
        self._note_projects(str(row.get("op_id") or ""), pid)
        label = lanes.label(wanted)
        return f"已切换为{label}" if changed else f"这个专项本来就是{label}"

    def revisit_now(self, state, chat, row, payload) -> str:
        """立即看 on a topic's 定时回看 (app/panels/revisits.py trigger_now)."""
        topic = str(row.get("topic_key") or "")
        if not TOPIC_ID.fullmatch(topic):
            raise ValueError("没有话题编号")
        set_at = payload.get("set_at")
        if isinstance(set_at, bool) or not isinstance(set_at, (int, float)) or set_at != set_at or set_at <= 0:
            raise ValueError("没有预约时刻 set_at")
        if self.runtime.access.is_owner(self.runtime.owner_open_id or "") is not True:
            raise ValueError("只有你能触发立即回看")
        self.topic(state, chat, topic)
        found = revisits.read(state, topic) if revisits.enabled() else {}
        if not found or found.get("chat_id") != chat:
            raise ValueError("这条定时回看已经没有了（已经回看过，或已取消）")
        if abs(float(found.get("set_at") or 0) - float(set_at)) >= 0.001:
            raise ValueError("这条定时回看已经换成了新的，没有触发，请看页面上最新的")
        if found.get("state") == revisits.FIRED:
            return "Covey 已经在回看了"
        from covey.app.panels import revisits as revisit_panel
        if not revisit_panel.trigger_now(state, topic, set_at, revisits=getattr(self.env, "revisits", None)):
            raise ValueError("这条定时回看状态已变化，请刷新查看最新状态")
        if self.on_touch is not None:
            self.on_touch(topic)
        self.runtime.log(f"revisit triggered now from the page topic={topic[-8:]}")
        return "已安排立即回看"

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

    @staticmethod
    def subagents_hold(topic: str) -> bool:
        """Whether ``topic``'s @-model subagents hold what the owner queues (app/invited_subagents.py holds_queue)."""
        from covey.app import invited_subagents
        return bool(invited_subagents.holds_queue(topic))

    def drain_queued_inputs(self, state: Path, chat: str) -> list[str]:
        """Claim and submit the head queued input for any topic whose previous turn ended normally and is not
        explicitly ended (web_ended.holds), holding while invited subagents or a multi-model council is active."""
        import os
        from covey.core import look, model_council as core_council, queued_inputs, web_ended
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
                continue
            if core_council.topic_council_active(state, topic):
                continue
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
                    continue
                lead = projects.lead_record(state, topic, chat)
                app = self.lead_app(state, lead) if lead else self.topic(state, chat, topic)[0]
                owner = self.runtime.owner_open_id or ""
                remember_topic_message(state, topic, chat, message)
                where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
                if where.topic_id != topic:
                    error = "话题对不上"
                else:
                    text = str(item["text"])
                    if not any(str(h.get("message_id") or "") == message for h in recent_history(where.history_path, limit=40)):
                        append_history(where.history_path, "user", text, {"message_id": message, "chat_id": chat, **({"sender_id": owner} if owner else {})})
                    if app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner) is None:
                        error, refused = "排不上这一轮", True
            except Exception as exc:  # noqa: BLE001 - isolate per-topic drain errors
                error = type(exc).__name__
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
