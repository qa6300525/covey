"""话题转交管家 (docs/architecture.md 话题转交管家, docs/projects.md 在话题里说开专项, COVEY_PROJECTS=1 with the butler on):
what the owner asks of a topic that only the butler can do (open a project, put this topic into one, open another topic,
hand something to another topic, set, change or stop a 周期任务) goes from the topic to the butler, so he does not say it
again at the top level. The butler sees every project and topic (its snapshot, projects_list), so it, not the topic, judges
whether a project for it is there already; 周期任务 are the butler's tools alone (core/butler_tool_specs.py SCHEDULE_TOOLS: a
schedule starts a butler turn, which routes it), so a topic asks for one this way instead of trying cron or a loop of its own.

- The rule (``rule``: ``RULE``, or ``SCHEDULE_RULE`` with 周期任务 on (core/schedules.py enabled); ``offered``; app/turns/runs.py
  puts it after the checkpoint file): in the owner's own turn (``direct``: his
  Feishu message, his words from the web page or his answer to the topic's question (``owner_answer``), his by rule 11's
  ``owner_turn``; not a hand-on of the butler's or a lead's, an answer the butler or a lead gave for him, a wake-up, a
  revisit, an automatic retry, a 协作 turn) of an ordinary topic or a project's
  topic in a chat with a butler; not the butler's family (its leads too), not a 代答 topic. The topic writes
  ``ask_butler`` ({ask, why, background}, ``wanted``) into its checkpoint and says in its reply that it is handed on;
  ``background`` (what the butler needs that the owner's words do not say: what a 周期任务's turn is to look at, where its
  result goes) is for the butler's model only (``butler_prompt``), not the message shown.
- Handed on (``collect``, the Bridge once the turn's runner is gone: app/turns/detached.py after_job, never in a task runner,
  which queues no job): a turn that ended well (done or waiting_user, its reply authorized: rule 5) with ``ask_butler``
  is handed on once (its record <state>/butler-asks/<key>.json is written before anything is sent, rule 1; the same
  words of the same topic within SAME_DAYS days are not handed again, a later turn copying its checkpoint): a text
  message of the bot's at the top level of the chat (``message_text``: "↪ T12 转给管家", the owner's words in the topic,
  the topic's reading of them; the butler's model also reads his words whole, ``butler_prompt``: a forward's messages, the
  message he quoted, W0-3), then a turn of the butler's on that message, queued (never a 补充 of a running one) with
  the turn source ``handover`` (core/turn_source.py: the owner asserted it, the Bridge recorded it, its origin the topic
  and the owner's message). The butler answers it as any of his turns (its rule: app/prompts.py ASKED_RULE), its answer
  under that message, and one line of it in the topic's thread (``answered``: seen where it was asked, T1142).
- 交回 (T1142, with 协作 on): an ask with ``"back": true`` (``BACK_RULE``) wants the result of what the butler opens or hands
  on: its record keeps ``back``, the butler's model is told it goes back by itself (``BACK_NOTE``), and the topics the
  butler's turn opens or hands it to are linked to the asking topic (``back_of``; app/butler/butler_topics.py link_back,
  app/collab/collab_flow.py hand_back), whose next turn goes on with their result.
- Not handed on: no butler can take it (the butler off, its Harness not available), the message did not go out (a send
  that may have gone is never sent again, rule 1) or the butler's turn could not be queued: a line in the topic's thread
  says so (``NOT_HANDED``) and the owner says it to the butler himself. A step that raises counts as what it left (the
  message not sent, perhaps sent, or the turn not queued): never ``sending`` or ``sent`` with nothing said. An automatic
  retry's ask is not handed on either, and its thread says so (the rule is not in such a turn; a copied checkpoint would
  else be taken as handed on).
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

from covey.app import answers
from covey.app.questions import provenance
from covey.app.butler.butler_handoff import asked, build_handoff, carry, make_handoff_ref, model_words, summary
from covey.core import butler, butler_opened, projects, schedules, triage, turn_source
from covey.core.channel_ids import is_owner_direct_message_id
from covey.core.attachments import attachment_block, listed_attachments, message_words
from covey.core.checkpoint import read_checkpoint
from covey.core.history_storage import append_history, history_lines, maybe_save_full_text
from covey.core.jobs import context_for_job, find_job_record, job_field, job_key, records_dir
from covey.core.locks import resource_lock
from covey.core.state import epoch_seconds, read_for_write, read_object, write_json
from covey.core.statuses import OPEN_QUESTIONS, retry_pending, retry_queued
from covey.core.store import directory_store
from covey.core.text import cut, kept_lines
from covey.core.topics import load_topic, remember_topic_message, route_message, topic_file, topic_label

FIELD = "ask_butler"
_log = logging.getLogger(__name__)
LEAD_FIELD = "ask_lead"
FOLDER = "butler-asks"
ASK_CHARS, WHY_CHARS, WORDS_CHARS = 400, 120, 200
OWNER_WORDS_MAX = 8000  # Saved full owner words cap on a butler-asks record (truncated with ellipsis if longer).
HANDOVER_HOPS = 12  # Cycle/depth bound when walking back answer- and retry_of chains.
HANDOVER_RECENT_SECONDS = 24 * 3600  # Completed/failed handovers shown in a project lead's state pack.
STATUS_RECEIPTS_KEPT = 6
BACKGROUND_CHARS = 1500  # A 周期任务's prompt is at most 2000 (core/schedules.py PROMPT_CHARS): the butler writes it from this.
ENDED_WELL = ("done", "waiting_user")
FAILED_STATUSES = ("failed", "cancelled", "interrupted")
ANSWER = "answer-"  # An answer's continuation: "answer-<question token>" (app/questions/questions.py).
NOT_HIS = ("main-", "lead-")  # The answer events of the butler's question_answer and a lead's project_answer.
SAME_DAYS = 7
TARGET_BUTLER, TARGET_LEAD = "butler", "lead"
LEAD_KEY_SUFFIX = ":lead"
MEMBER_ASK_KIND = "member_ask"
BUTLER_ONLY_HINT = (
    "新专项", "开专项", "开一个专项", "开个专项", "另开专项", "别的专项", "其他专项", "迁入", "移出专项",
    "专项外", "跨专项", "独立话题", "不属于本专项", "不属于这个专项", "专项以外",
    "周期任务", "定期", "定时提醒", "每天", "每周", "工作日", "每隔",
)
# Put after the checkpoint file in the owner's own turns of a topic (app/turns/runs.py ``_ask_note``), only where ``offered``.
RULE = ("要管家办的事：用户这一轮要的事只有管家能办（开专项、把这个话题收进某个专项、另开一个话题、交给别的话题）时，"
        "不要请他再去对管家说一遍：在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚：专项名、目标、"
        "要收进的话题（这个话题算一个）\",\"why\":\"一句：为什么要管家办\"}，回复里说这件事交给管家了。"
        "本轮结束后 Bridge 把它连同用户这一轮的原话交给管家；管家看得到全部专项和话题，"
        "开新专项还是归进已有的由它判断，你不用猜有哪些专项。用户只是问要不要开、或这件事你自己能做，就不写。")
# RULE with 周期任务 on (core/schedules.py enabled): a schedule is the butler's alone (a topic spent half an hour finding a way
# to set one itself), so the topic hands it on with what the schedule's turn will need, which it alone knows.
SCHEDULE_RULE = (
    "要管家办的事：用户这一轮要的事只有管家能办（开专项、把这个话题收进某个专项、另开一个话题、交给别的话题、建或改、停周期任务）时，"
    "不要请他再去对管家说一遍：在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚：专项名、目标、"
    "要收进的话题（这个话题算一个）；周期任务写规则（每天、工作日、每周几或每隔几小时，几点）和每次要做的事\","
    "\"why\":\"一句：为什么要管家办\",\"background\":\"管家办这件事要知道、用户原话里没有的背景：周期任务到点那一轮看不到这里的对话，"
    "写清看哪里、怎么算正常、异常怎么办，结果交回这个话题还是由管家判断\"}，回复里说这件事交给管家了。"
    "本轮结束后 Bridge 把它连同用户这一轮的原话交给管家；管家看得到全部专项和话题，"
    "开新专项还是归进已有的由它判断，你不用猜有哪些专项。用户只是问要不要开、或这件事你自己能做，就不写。"
    "周期任务只有管家能建，不要用 crontab、Harness 自带的定时工具或后台循环自己搭；只等一次外部结果的用到点回来看。")
# Added to RULE / SCHEDULE_RULE with 协作 on (core/turn_source.py enabled): ``back`` asks that the topics the butler opens or
# hands it to give their result back here (交回, app/collab/collab_flow.py hand_back), so the topic goes on with it itself (T1142).
BACK_RULE = ("要别的话题做完把结论交回这里时（换一家模型另开一个话题来做或审、请别的话题查清楚），ask_butler 里再加 "
             "\"back\":true：管家开话题或交给它之后，Bridge 等它做完把结论交回这个话题，你接着做、合起来交给用户；"
             "回复里说做完会交回这里，不用让用户去别处找。")
# Rules for a member topic of an active project: in-project collaboration goes directly to the project's lead via
# ``ask_lead``, while ``ask_butler`` stays strictly for out-of-project butler-only actions.
MEMBER_LEAD_RULE = (
    "要本专项负责人办的事：你是专项里的子话题，用户这一轮要在本专项内协作（换一家模型另开只读话题审视、开同专项并行子话题、"
    "请同专项别的话题配合）时，不要绕开负责人去写 ask_butler，也不要让用户去别处重说：在检查点写 ask_lead："
    "{\"ask\":\"要负责人办什么，用用户的说法写清楚\",\"why\":\"一句：为什么要负责人办\","
    "\"background\":\"负责人派活要知道、用户原话里没有的背景\"}，回复里说已交给本专项负责人处理。"
    "本轮结束后 Bridge 会把请求连同用户这一轮的原话全文和附件直接写入负责人收件箱并叫醒负责人。"
)
MEMBER_BACK_RULE = (
    "要负责人派出的同专项话题做完把结论交回这里时（如换一家模型审完交回本话题），ask_lead 里再加 \"back\":true："
    "负责人开话题或交给它之后，Bridge 等它做完把结论交回这个话题，你接着合起来交给用户；"
    "回复里说做完会交回这里，不用让用户去别处找。"
)
MEMBER_BUTLER_RULE = (
    "要管家办的事（只限跨出本专项）：只有用户这一轮明确提出本专项外的事（另开新专项、迁入别的专项、开本专项外的独立话题）时，"
    "才在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚\",\"why\":\"一句：为什么本专项办不了、要管家办\"}，"
    "回复里说已交给管家；本专项内的换模型审视、并行子话题和话题配合一律写 ask_lead，不要写 ask_butler。"
)
MEMBER_BUTLER_SCHEDULE_RULE = (
    "要管家办的事（只限跨出本专项）：只有用户这一轮明确提出本专项外的事（另开新专项、迁入别的专项、开本专项外的独立话题、"
    "建或改、停周期任务）时，才在检查点写 ask_butler：{\"ask\":\"要管家办什么，用用户的说法写清楚；周期任务写规则和每次要做的事\","
    "\"why\":\"一句：为什么本专项办不了、要管家办\",\"background\":\"周期任务到点那一轮要知道的背景\"}，回复里说已交给管家；"
    "本专项内的换模型审视、并行子话题和话题配合一律写 ask_lead，不要写 ask_butler。"
    "周期任务只有管家能建，不要用 crontab 或后台循环自己搭；只等一次外部结果的用到点回来看。"
)
# What the butler's model reads of an ask with ``back`` (``butler_prompt``), with 协作 on.
BACK_NOTE = ("{label} 要这件事做完把结论交回它：你照常开话题或交给已有话题，那个话题做完 Bridge 会把结论交回 {label}，"
             "它接着合起来交给用户；你不用转述，也不用等。")
# What the butler's model reads of an ask from a project's lead (``butler_prompt``): identify the source project and
# prevent bouncing derived out-of-project requests back via project_send.
LEAD_NOTE = ("来源专项：「{project_name}」（id={project_id}）。这是该专项负责人转出的本专项外衍生需求，"
             "不要用 project_send 弹回「{project_name}」，也不要把负责人话题塞进 topics；"
             "请按用户原话决定另开新专项、转给别的专项、开独立话题或建、改、停周期任务。")
# The butler's answer and lifecycle status receipts in the asking topic's thread (``answered``).
ANSWERED_LINE = "↩ 管家回复（{label} 转的事）：{text}"
WAITING_LINE = "⏳ 管家正在等你确认（{label} 转的事）：{text}（请在私聊问题卡确认）"
WAITING_PLAIN = "⏳ 管家正在等你确认（{label} 转的事），请在私聊问题卡确认。"
FAILED_LINE = "⚠️ 管家处理未完成（{label} 转的事）：{text}"
BUTLER_QUEUED_LINE = "⏳ 已转交管家，排队处理中：{ask}"
BUTLER_RUNNING_LINE = "⏳ 管家正在处理（{label} 转的事）：{ask}"
LEAD_HANDED_LINE = "↪ 已交给本专项「{project_name}」负责人处理：{ask}"
LEAD_QUEUED_LINE = "⏳ 已交给本专项「{project_name}」负责人，排队处理中：{ask}"
LEAD_RUNNING_LINE = "⏳ 专项「{project_name}」负责人正在处理（{label} 转的事）：{ask}"
LEAD_ANSWERED_LINE = "↩ 专项「{project_name}」负责人已处理（{label} 转的事）：{text}"
LEAD_WAITING_LINE = "⏳ 专项「{project_name}」负责人正在等你确认（{label} 转的事）：{text}（请在问题卡确认）"
LEAD_WAITING_PLAIN = "⏳ 专项「{project_name}」负责人正在等你确认（{label} 转的事），请在问题卡确认。"
LEAD_FAILED_LINE = "⚠️ 专项「{project_name}」负责人处理未完成（{label} 转的事）：{text}"
LEAD_RETRY_LINE = "⚠️ 这一轮是自动重试，要本专项负责人办的事没有转过去（只有你亲自发的那一轮才转）。请直接在话题里再说一句。"
ANSWERED_CHARS = 300
HEAD = "↪ {label} 转给管家"  # The message's first line, as the butler's rule names it.
NOT_HANDED = {
    "no_butler": "⚠️ 这件事没能交给管家：管家现在没有开（或它的 Harness 不可用）。请直接在私聊里对管家说。",
    "failed": "⚠️ 这件事没能交给管家：消息没发出去。请直接在私聊里对管家说。",
    "uncertain": "⚠️ 交给管家的消息可能没发出去：私聊里没看到“↪ {label} 转给管家”的话，请直接对管家说。",
    "not_queued": "⚠️ “↪ {label} 转给管家”那条消息发出去了，但管家的这一轮没排上。请引用那条消息对管家再说一遍。",
    "retry": "⚠️ 这一轮是自动重试，要管家办的事没有转过去（只有你亲自发的那一轮才转）。请直接在私聊里对管家说。",
}


def enabled() -> bool:
    """Whether a topic may hand work to the butler: COVEY_PROJECTS=1 and the butler on (core/butler.py enabled)."""
    return projects.enabled() and butler.enabled()


def member_project(state_dir, topic_id, chat_id="") -> dict:
    """The active project record when ``topic_id`` is a member topic of an active project in ``chat_id``; {} otherwise."""
    if not topic_id or not state_dir or not projects.enabled():
        return {}
    state = Path(state_dir)
    found = projects.topic_project(state, str(topic_id))
    if found is None or found.role != projects.MEMBER:
        return {}
    record = projects.read_record(state, found.id)
    if not record or record.get("state") != projects.ACTIVE:
        return {}
    if chat_id and str(record.get("chat_id") or "") not in ("", str(chat_id)):
        return {}
    return record


def rule(member: bool = False) -> str:
    """The rule a turn ``offered`` it carries: for ordinary topics ``SCHEDULE_RULE``/``RULE`` + ``BACK_RULE``; for
    member topics of an active project, ``MEMBER_LEAD_RULE`` (+ ``MEMBER_BACK_RULE``) for in-project collaboration plus
    narrowed ``MEMBER_BUTLER_RULE``/``MEMBER_BUTLER_SCHEDULE_RULE`` for out-of-project butler-only actions."""
    if member:
        lead_part = MEMBER_LEAD_RULE + (MEMBER_BACK_RULE if turn_source.enabled() else "")
        butler_part = MEMBER_BUTLER_SCHEDULE_RULE if schedules.enabled() else MEMBER_BUTLER_RULE
        return lead_part + "\n" + butler_part
    return (SCHEDULE_RULE if schedules.enabled() else RULE) + (BACK_RULE if turn_source.enabled() else "")


retried = provenance.retried  # The one test of an automatic retry (app/questions/provenance.py).


def owner_answer(state_dir, message_id) -> bool:
    """Whether ``message_id`` is the continuation of an answer the owner gave himself (on the question card, from the web
    page, or a message of the topic taken as one): "answer-<token>" of a question on record that neither the butler
    (question_answer, "main-…") nor a lead (project_answer, "lead-…", its 分流 answered) answered for him. Never raises.
    Only for a job without ``turn_source`` (``direct``): a stamped answer says so in its source."""
    token = message_id.removeprefix(ANSWER) if message_id.startswith(ANSWER) else ""
    if not state_dir or not token or "/" in token or token.startswith("."):
        return False
    try:
        question = read_object(Path(state_dir) / "questions" / (token + ".json"))
    except (OSError, ValueError):
        return False
    return (bool(question) and triage.state(question) != triage.ANSWERED
            and not str(question.get("answer_event") or "").startswith(NOT_HIS))


def direct(job, access, state_dir="") -> bool:
    """Whether ``job`` (a job or its record) is the owner's own words to the topic: started by his Feishu message, his
    words from the web page or his answer to the topic's question (``owner_answer``, read under ``state_dir``; not the
    butler's or a lead's hand-on or answer, a wake-up, a revisit), of a source whose words are his as before (no 协作
    turn), not an automatic retry, and his (app/access.py owner_turn)."""
    if provenance.owner_said(job, access):
        return True
    if turn_source.of(job) is not None:
        return False  # A stamped job says whose words it carries (a stamped answer is the owner's by its origin.question).
    message = str(job_field(job, "message_id") or "")  # Without the field: the answer's question record says who answered.
    return (owner_answer(state_dir, message) and not retried(job)
            and bool(access.owner_turn(str(job_field(job, "chat_id") or ""), str(job_field(job, "sender_id") or ""))))


def is_lead_topic(state_dir, topic_id, chat_id="") -> bool:
    """Whether ``topic_id`` is a project's lead topic in ``state_dir`` (works whether or not butler.configure_state ran)."""
    if not topic_id:
        return False
    return (butler.is_lead(topic_id, chat_id)
            or (bool(state_dir) and projects.is_lead_topic(Path(state_dir), topic_id, str(chat_id or "") or None)))


def lead_project(state_dir, topic_id, chat_id="") -> dict:
    """The project record when ``topic_id`` is a project's lead topic; {} otherwise."""
    if not topic_id or not state_dir or not is_lead_topic(state_dir, topic_id, chat_id):
        return {}
    state = Path(state_dir)
    record = projects.lead_record(state, topic_id, str(chat_id or "") or None)
    if record:
        return record
    found = projects.topic_project(state, topic_id)
    if found is not None and found.role == projects.LEAD:
        return projects.read_record(state, found.id)
    return {}


def asker_label(state_dir, topic_id, chat_id="") -> str:
    """How ``topic_id`` is named in HEAD, message_text, NOT_HANDED and ANSWERED_LINE:
    '专项「名称」负责人' for a project's lead, else its topic label (T12) or short id."""
    if topic_id and is_lead_topic(state_dir, topic_id, chat_id):
        record = lead_project(state_dir, topic_id, chat_id)
        name = cut(" ".join(str(record.get("name") or "").split()), projects.NAME_CHARS) or "专项"
        return f"专项「{name}」负责人"
    return topic_label(state_dir, topic_id) or str(topic_id or "")[:8]


def reply_root(state_dir, topic_id, chat_id) -> tuple[str, bool]:
    """``(feishu_root_message_id, same_chat)`` for ``topic_id`` in ``chat_id``: a project lead's thread root is its
    专项卡 message id (its topic.json keeps root_id empty); an ordinary topic uses root_id."""
    state = Path(state_dir)
    if not topic_id or not chat_id:
        return "", False
    if is_lead_topic(state, topic_id, chat_id):
        proj = lead_project(state, topic_id, chat_id)
        if proj:
            if str(proj.get("chat_id") or "") != chat_id:
                return "", False
            return projects.card_message(proj), True
    try:
        data = load_topic(state, topic_id)
    except (OSError, ValueError):
        return "", False
    if not data or str(data.get("chat_id") or "") != chat_id:
        return "", False
    return str(data.get("root_id") or ""), True


def topic_ok(state_dir, topic_id, chat_id, access) -> bool:
    """Whether ``topic_id`` may hand on: an ordinary topic, a project's topic, or a project's lead of a chat with a
    butler; never the butler's own root or tracks, never a 代答 topic."""
    if not topic_id or not access.agent_chat(chat_id):
        return False
    if butler.is_butler_topic(topic_id, chat_id) and not is_lead_topic(state_dir, topic_id, chat_id):
        return False
    try:
        return not load_topic(Path(state_dir), topic_id).get("proxy")
    except (OSError, ValueError):
        return False


def offered(access, state_dir, job, topic_id="") -> bool:
    """Whether ``job``'s turn message carries the checkpoint rule (``rule``): on (``enabled``), the owner's own turn,
    a non-lead topic that may hand on (``topic_id``, else the job's; a lead uses project_ask_butler)."""
    topic_id = str(topic_id or job_field(job, "topic_id") or "")
    chat_id = str(job_field(job, "chat_id") or "")
    return (enabled() and not is_lead_topic(state_dir, topic_id, chat_id) and direct(job, access, state_dir)
            and topic_ok(state_dir, topic_id, chat_id, access))


def _parse_ask(raw) -> dict | None:
    if isinstance(raw, str):
        raw = {"ask": raw}
    if not isinstance(raw, dict):
        return None
    ask = " ".join(str(raw.get("ask") or "").split())
    if not ask:
        return None
    background = "\n".join(" ".join(line.split()) for line in str(raw.get("background") or "").strip().splitlines()).strip()
    return {"ask": cut(ask, ASK_CHARS), "why": cut(" ".join(str(raw.get("why") or "").split()), WHY_CHARS),
            **({"background": background[:BACKGROUND_CHARS - 1] + "…" if len(background) > BACKGROUND_CHARS else background}
               if background else {}), **({"back": True} if raw.get("back") is True else {})}


def wanted(cp) -> dict | None:
    """The checkpoint's ``ask_butler`` as {ask, why} (a text alone is the ask), cut to what is shown, with ``background``
    (its lines kept, at most BACKGROUND_CHARS) when it has one and ``back`` (交回: BACK_RULE) when it says true; None without
    an ask."""
    return _parse_ask(cp.get(FIELD)) if isinstance(cp, dict) else None


def wanted_lead(cp) -> dict | None:
    """The checkpoint's ``ask_lead`` (in-project collaboration routed to the project's lead) parsed like ``wanted``."""
    return _parse_ask(cp.get(LEAD_FIELD)) if isinstance(cp, dict) else None


def should_redirect_to_lead(ask: dict) -> bool:
    """Whether an ``ask_butler`` written by an active project member topic should route to its project lead instead:
    an ask requesting ``back: true`` hand-back that does not explicitly ask for a butler-only action (new/other project
    or schedule)."""
    if not isinstance(ask, dict) or not ask.get("back"):
        return False
    combined = f"{ask.get('ask') or ''} {ask.get('why') or ''}"
    return not any(token in combined for token in BUTLER_ONLY_HINT)


def record_path(state_dir, key) -> Path:
    return Path(state_dir) / FOLDER / (hashlib.sha256(str(key).encode()).hexdigest()[:32] + ".json")


def lead_record_path(state_dir, key) -> Path:
    """Dedicated record file for a member-to-lead handover so same-turn ask_lead and ask_butler never collide."""
    raw = str(key or "")
    lead_key = raw if raw.endswith(LEAD_KEY_SUFFIX) else raw + LEAD_KEY_SUFFIX
    return record_path(state_dir, lead_key)


def ask_record_path(state_dir, key, target: str = TARGET_BUTLER) -> Path:
    """Resolve the record file for ``(key, target)``, falling back to legacy unsuffixed files for old lead records."""
    if target == TARGET_LEAD:
        dedicated = lead_record_path(state_dir, key)
        if dedicated.exists():
            return dedicated
        legacy = record_path(state_dir, key)
        if legacy.exists():
            try:
                if read_for_write(legacy).get("target") == TARGET_LEAD:
                    return legacy
            except (OSError, ValueError) as exc:
                _log.warning("ask_record_path legacy unreadable key=%s: %s", str(key)[:16], type(exc).__name__)
        return dedicated
    return record_path(state_dir, key)


def same_words(text) -> str:
    return "".join(str(text or "").split())


HANDED = ("sending", "sent", "uncertain", "not_queued")  # Words that reached the butler, or may have: not handed again.


def handed_before(state_dir, topic_id, ask, now, *, target: str = TARGET_BUTLER) -> bool:
    """Whether ``topic_id`` handed the same words on to ``target`` in the last SAME_DAYS days (a later turn that copied
    its checkpoint); words that certainly did not reach the target (no butler, a send that failed) may go with a later turn."""
    try:
        paths = list((Path(state_dir) / FOLDER).glob("*.json"))
    except OSError:
        return False
    words = same_words(ask)
    for path in paths:
        record = read_object(path)
        rec_target = str(record.get("target") or TARGET_BUTLER)
        if (record.get("topic_id") == topic_id and rec_target == target and same_words(record.get("ask")) == words
                and record.get("state") in HANDED and now - float(record.get("at") or 0) < SAME_DAYS * 86400):
            return True
    return False


HISTORY_LOOK = 400  # Lines of the topic's history read back, newest first, for the owner's message.


def owner_words(state_dir, topic_id, message_id, key) -> str:
    """The owner's words the turn began with, as the Bridge took them in: the user line of ``message_id`` in the topic's
    history (core/attachments.py message_words: without the blocks the Bridge added), else the turn's record
    (app/butler/butler_handoff.py asked)."""
    path = topic_file(Path(state_dir), topic_id).parent / "history.jsonl"
    try:
        for number, line in enumerate(history_lines(path, newest_first=True)):
            if number >= HISTORY_LOOK:
                break
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") == "user" and row.get("message_id") == message_id:
                words = message_words(str(row.get("display_content") or row.get("content") or ""))
                if words:
                    return words
    except OSError:
        pass
    return asked(state_dir, key).words


def summarize_words(words, limit=WORDS_CHARS) -> str:
    """Short one-line preview of the owner's words for display: when a question-card answer skipped questions
    (``answers.SKIPPED``), prioritize actual answers and owner supplements ahead of the skipped-question boilerplate so
    the owner's real directive is never chopped off at ``limit``."""
    raw = str(words or "")
    if answers.SKIPPED in raw and raw.lstrip().startswith(answers.ANSWER_START):
        parts = answers.answer_parts(raw)
        if parts:
            answered_items, notes, skipped, pending_q = [], [], 0, ""
            for kind, body in parts:
                if kind == "question":
                    pending_q = body
                elif kind == "answer":
                    choices = [part.strip() for part in body.split("；") if part.strip()]
                    real = [part for part in choices if part != answers.SKIPPED]
                    if real:
                        joined = "；".join(real)
                        answered_items.append(f"{cut(pending_q, 32)}：{joined}" if pending_q else joined)
                    else:
                        skipped += 1
                    pending_q = ""
                elif kind == "note":
                    cleaned = " ".join(body.split())
                    if cleaned:
                        notes.append(cleaned)
            segments = []
            if answered_items:
                segments.append("；".join(answered_items))
            if notes:
                segments.append("补充说明：" + "；".join(notes))
            if skipped:
                segments.append(f"跳过 {skipped} 题")
            if segments:
                return cut("；".join(segments), limit)
    return cut(" ".join(raw.split()), limit)


def message_text(label, ask, words) -> str:
    """The message the butler's turn reads, as the owner sees it at the top level: the owner's words first (what the butler
    goes by), then the topic's reading of them (a note)."""
    said = summarize_words(words, WORDS_CHARS)
    return "\n".join((HEAD.format(label=label), *((f"你在 {label} 说：{said}",) if said else ()), f"{label} 转交说明：{ask}"))


def handover_words(text) -> str:
    """The owner's words of a 话题转交管家 message (``message_text``: "↪ T12 转给管家", "你在 T12 说：…",
    "T12 转交说明：…", then his message whole after ``WHOLE_HEAD`` when it was longer): his message whole when it is
    there, else what follows 说：; never the topic's reading, background or trailing notes. ``text`` as it is for any
    other message."""
    lines = str(text or "").split("\n")
    if not lines or not lines[0].startswith("↪ ") or "转给管家" not in lines[0]:
        return text
    for at, line in enumerate(lines):
        if line.startswith("用户在 ") and "的原话全文" in line:
            body = []
            for after in lines[at + 1:]:
                if after.startswith(">"):
                    body.append(after[1:].removeprefix(" "))
                elif body:
                    break
                else:
                    body.append(after)
                    break
            return "\n".join(body).strip()
    said = [line.split("说：", 1)[1] for line in lines[1:2] if line.startswith("你在 ") and "说：" in line]
    return "\n".join(said).strip()


WHOLE_HEAD = "用户在 {label} 的原话全文（含合并转发和引用的消息，上面只是开头）："
BACKGROUND_HEAD = "{label} 补充的背景（只给你看；建周期任务时写进 prompt，到点那一轮看不到 {label} 的对话）："


def _owner_direct_message(record) -> bool:
    mid = str((record or {}).get("message_id") or "")
    return is_owner_direct_message_id(mid) or mid.startswith("talk-") or turn_source.kind(record) == turn_source.OWNER


def whole_words(record, words, state_dir=None, *, shown="") -> str:
    """The owner's full words of the topic's turn ``record``, including merged forwards, quoted messages, question-card
    answers, and mid-run supplements (when ``state_dir`` is given); '' only when the displayed summary ``shown`` (by
    default ``summarize_words(words)``) already contains the full text without truncation or omission."""
    record = record or {}
    mid = str(record.get("message_id") or "")
    key = str(record.get("key") or "")
    if _owner_direct_message(record):
        if state_dir and key:
            owner = asked(state_dir, key)
            whole = owner.model_words or model_words(str(record.get("prompt_text") or ""))
        else:
            whole = model_words(str(record.get("prompt_text") or ""))
    elif mid.startswith(ANSWER):
        parts = []
        base = str(record.get("user_text") or "").strip()
        if base:
            parts.append(base)
        if state_dir and key:
            owner = asked(state_dir, key)
            extra = [text for text in owner.full[1:] if str(text).strip()]
            parts.extend(extra)
        whole = "\n\n".join(parts).strip()
    else:
        return ""
    displayed = shown if shown else summarize_words(words, WORDS_CHARS)
    return whole if whole and " ".join(whole.split()) != " ".join(str(displayed or "").split()) else ""


def butler_prompt(text, label, whole, items=(), background="", back=False, *, lead_project=None) -> str:
    """What the butler's model reads of the handed-on message ``text``: the message itself, then the owner's words whole when
    there is more of them (``whole_words``), then the topic's ``background`` (``wanted``), then the attachments of his message
    (``items``, by the paths the topic got them at: ``carried``), then either ``LEAD_NOTE`` (anti-bounce for a project lead,
    no auto hand-back in phase 1) or, for an ordinary topic's ask with ``back`` and 协作 on, ``BACK_NOTE``; the card and
    history show ``text`` alone."""
    out = text
    if whole:
        out += "\n\n" + WHOLE_HEAD.format(label=label) + "\n" + "\n".join("> " + line for line in whole.split("\n"))
    if background:
        out += "\n\n" + BACKGROUND_HEAD.format(label=label) + "\n" + background
    if items:
        out += f"\n\n用户在 {label} 的这条消息带了附件：{summary(items)}（本机路径列在下面，直接读取）\n" \
               + "\n".join(attachment_block(items))
    if lead_project:
        pid = str(lead_project.get("id") or "")
        pname = cut(" ".join(str(lead_project.get("name") or "").split()), projects.NAME_CHARS) or "专项"
        out += "\n\n" + LEAD_NOTE.format(project_name=pname, project_id=pid or "未知")
    elif back and turn_source.enabled():
        out += "\n\n" + BACK_NOTE.format(label=label)
    return out


def carried(state_dir, record, chat) -> list:
    """The attachments of the owner's turn ``record`` (direct message, question-card continuation, and any mid-run
    supplements), validated under the topic's or state directory's incoming_media; [] when none."""
    record = record or {}
    mid = str(record.get("message_id") or "")
    if not (_owner_direct_message(record) or mid.startswith(ANSWER)):
        return []
    state, topic = Path(state_dir), str(record.get("topic_id") or "")
    roots = (state / "topics" / topic / "incoming_media", state / "incoming_media")
    key = str(record.get("key") or "")
    owner = asked(state, key) if key else None
    items = list(owner.attachments) if owner and owner.attachments else []
    for item in listed_attachments(str(record.get("prompt_text") or "")):
        if item not in items:
            items.append(item)
    return carry(items, roots) if items else []


def collect(gateway, job, ctx) -> None:
    """After a task's runner exited: its ``ask_butler`` handed on, as the module says. Never raises. Nothing in a task
    runner (app/turns/detached.py after_job calls none there): a runner queues no job; its Bridge hands it on once it exits."""
    if getattr(gateway.runtime, "in_runner", False):
        return
    try:
        if not enabled():
            return
        record = find_job_record(ctx.state_dir, str(getattr(job, "message_id", "") or ""))
        path = str((record or {}).get("checkpoint_path") or "")
        ask = wanted(read_checkpoint(Path(path))) if path else None
        if not ask:
            return
        hand_on(gateway, job, ctx, record, ask)
    except Exception as exc:  # noqa: BLE001 - the turn's ending goes on; the checkpoint keeps the ask
        gateway.runtime.log(f"butler ask collect failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}: {str(exc)[:200]}")


def hand_on(gateway, job, ctx, record, ask) -> None:
    state, access = Path(ctx.state_dir), gateway.runtime.access
    topic, chat, key = str(record.get("topic_id") or ""), str(record.get("chat_id") or ""), str(record.get("key") or "")
    from_lead = is_lead_topic(state, topic, chat)
    member_proj = {} if from_lead else member_project(state, topic, chat)
    redirected_candidate = bool(member_proj) and should_redirect_to_lead(ask)
    reason = ("not-finished" if record.get("status") not in ENDED_WELL
              else "not-authorized" if not record.get("verified_reply_authorized")
              else "retry" if retried(record) or retried(job)
              else "not-the-owners" if not direct(record, access, state)
              else "topic" if not topic_ok(state, topic, chat, access) else "")
    if reason or not key:
        if reason == "retry" and redirected_candidate:
            gateway.runtime.log(f"butler ask ignored reason=retry-redirected-to-lead job=#{record.get('job_id')}")
            return
        gateway.runtime.log(f"butler ask ignored reason={reason or 'no-key'} job=#{record.get('job_id')}")
        if reason == "retry" and topic_ok(state, topic, chat, access):
            tell(gateway, job, ctx, record, "retry", asker_label(state, topic, chat))
        return
    path, now = record_path(state, key), time.time()
    if redirected_candidate:
        lead_rec = read_object(ask_record_path(state, key, TARGET_LEAD))
        if lead_rec.get("redirected_from_butler") or handed_before(state, topic, ask["ask"], now, target=TARGET_LEAD):
            gateway.runtime.log(f"butler ask skipped job=#{record.get('job_id')}: handled via project lead")
            return
    proj = lead_project(state, topic, chat) if from_lead else {}
    pid = str(proj.get("id") or "")
    pname = cut(" ".join(str(proj.get("name") or "").split()), projects.NAME_CHARS) if proj else ""
    member_pid = str(member_proj.get("id") or "")
    member_pname = cut(" ".join(str(member_proj.get("name") or "").split()), projects.NAME_CHARS) if member_proj else ""
    label = asker_label(state, topic, chat)
    want_back = bool(ask.get("back")) and not from_lead  # Phase 1: no auto hand-back for project leads.
    with resource_lock("butler-ask", str(path)):  # The Bridge's own lock: collect runs in the Bridge alone.
        if path.exists() and read_for_write(path):
            return  # Handed on (or tried) once already: a turn read twice hands on once.
        if handed_before(state, topic, ask["ask"], now, target=TARGET_BUTLER):
            gateway.runtime.log(f"butler ask skipped job=#{record.get('job_id')}: the same words were handed on")
            return
        words = owner_words(state, topic, str(record.get("message_id") or ""), key)
        shown_said = summarize_words(words, WORDS_CHARS)
        full_words = whole_words(record, words, state, shown=shown_said)
        full_owner = full_words or words
        saved_owner = model_words(full_owner)
        if len(saved_owner) > OWNER_WORDS_MAX:
            saved_owner = saved_owner[:OWNER_WORDS_MAX - 1].rstrip() + "…"
        items = carried(state, record, chat)
        text = message_text(label, ask["ask"], words)
        prompt = butler_prompt(text, label, full_words, items,
                               ask.get("background", ""), back=want_back, lead_project=proj or None)
        ask_ref = make_handoff_ref(
            "ask_butler", from_room=f"lead:{pid}" if (from_lead and pid) else f"topic:{topic}", to_room="butler",
            from_job_key=key, source_message_id=str(record.get("message_id") or ""),
        )
        handoff = build_handoff(
            "handover", by="lead" if from_lead else "topic", task_text=ask["ask"], origin_text=full_owner, items=items,
            meta={"from_job_key": key, "source_topic_id": topic,
                  "source_message_id": str(record.get("message_id") or ""), "at": now,
                  **({"project_id": pid} if from_lead and pid else {}),
                  **({"member_project_id": member_pid} if member_pid else {}),
                  **({"handoff_ref": ask_ref} if ask_ref else {})},
        )
        group = chat in getattr(getattr(access, "spaces", None), "personal_groups", ())
        mine = {"job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat, "ask": ask["ask"],
                "why": ask["why"], "target": TARGET_BUTLER,
                **({"background": ask["background"]} if ask.get("background") else {}),
                **({"back": True} if want_back else {}),
                **({"from_lead": True, "project_id": pid, "project_name": pname} if from_lead else {}),
                **({"member_project_id": member_pid, "member_project_name": member_pname} if member_pid else {}),
                **({"owner_words": saved_owner} if saved_owner else {}),
                "text": text, "group": group, "state": "sending", "at": now}
        write_json(path, mine, ensure_ascii=False, indent=2)
    base = gateway.topics.apps[gateway.topics.default].harness.context
    owner = gateway.runtime.owner_open_id or ""
    event = {"chat_id": chat, "chat_type": "group" if group else "p2p", "sender_id": owner, "sender_type": "user",
             "message_type": "text"}
    from covey.feishu.transport import last_failure

    # What it settles as when a step raises: the message not sent, perhaps sent (never sent again, rule 1), sent with no
    # turn of the butler's; never left "sending" or "sent" with nothing to come of it and nothing said (T688).
    outcome, stage, queued = "", "failed", None
    try:
        app = gateway.butler.app_for(base, event, True)
        if app is None:
            outcome = "no_butler"
        else:
            stage = "uncertain"
            from covey.app import lane_routing
            suppress_dm = lane_routing.should_suppress_dm(state, record, topic_id=topic)
            if suppress_dm:
                from covey.core.web_sync import PREFIX
                stage = "not_queued"
                message = f"{PREFIX}handover-{path.stem[:24]}"
                mine = {**mine, "message_id": message, "sent_at": time.time(), "dm_suppressed": True}
            else:
                message = gateway.messenger.send_text(base.profile, chat, text,
                                                      gateway.voice.safe_key(f"butler-ask-{path.stem[:24]}"))
                if not message:
                    failure = last_failure()
                    outcome = "failed" if failure is not None and not failure.ambiguous else "uncertain"
                else:
                    stage, mine = "not_queued", {**mine, "message_id": message, "sent_at": time.time()}
            if message:
                with resource_lock("butler-ask", str(path)):
                    current = read_for_write(path) if path.exists() else {}
                    write_json(path, {**mine, **current, "message_id": message, "sent_at": mine["sent_at"],
                                      "state": "sent"}, ensure_ascii=False, indent=2)
                queued = queue_turn(gateway, base, app, chat, message, text, owner,
                                    (topic, str(record.get("message_id") or "")),
                                    prompt=prompt, handoff=handoff)
                outcome = "" if queued is not None else "not_queued"
    except Exception as exc:  # noqa: BLE001 - said in the topic as what became of it
        gateway.runtime.log(f"butler ask raised job=#{record.get('job_id')} as {stage}: "
                            f"{type(exc).__name__}: {str(exc)[:200]}")
        outcome = stage
    if outcome:
        return settle(gateway, job, ctx, record, path, mine, outcome, label)
    with resource_lock("butler-ask", str(path)):
        current = read_for_write(path) if path.exists() else {}
        merged = {**mine, **current, "state": "sent", "butler_job": queued}
        if not current.get("lifecycle"):
            merged["lifecycle"] = "queued"
            merged["lifecycle_at"] = time.time()
            merged["lifecycle_job"] = queued
        write_json(path, merged, ensure_ascii=False, indent=2)
    notify_web(gateway, topic)
    gateway.runtime.log(f"butler ask handed on job=#{record.get('job_id')} topic={topic[-8:]} "
                        f"message={mine['message_id'][-8:]}")


def queue_turn(gateway, base, app, chat, message, text, owner, origin, *, prompt="", handoff=None) -> str | None:
    """The butler's turn on ``message`` (the bot's message at the top level), queued behind whatever of the butler's runs:
    its topic.json as the settings say (app/butler/butler.py keep_topic), the message the butler's, its history line, and the job
    with the turn source ``handover``; its model reads ``prompt`` (``butler_prompt``: the owner's words whole), its card and
    history ``text``. The job's message id, None when it was not queued."""
    topic, said = origin
    app = gateway.topics.apps.get(gateway.butler.keep_topic(base, app, chat)) or app
    topic_id = butler.butler_topic_id(chat)
    remember_topic_message(base.state_dir, topic_id, chat, message)
    target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    if target.topic_id != topic_id:
        return None
    source = turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER,
                              origin={"topic": topic, "message_id": said, "chat": chat,
                                      **({"question": said.removeprefix(ANSWER)} if said.startswith(ANSWER) else {})})
    if app.submission.precheck(target, chat, message):
        return None  # Refused by the butler's model settings, said under the message: no history line left behind.
    full_path = maybe_save_full_text(target.history_path, message, text, prompt or text)
    append_history(target.history_path, "user", text,
                   {"message_id": message, "chat_id": chat,
                    **({"sender_id": owner} if owner else {}),
                    **({"full_text_path": full_path} if full_path else {})})
    job = app.submission.enqueue_chat_job(target, text, chat, message, prompt_content=prompt or text,
                                          sender_id=owner, source=source, handoff=handoff)
    return None if job is None else str(getattr(job, "message_id", "") or message)


def notify_web(gateway, topic: str) -> None:
    """Wake web sync right away for ``topic`` so handover receipts show without waiting for a full pass."""
    sync = getattr(gateway, "web_sync", None)
    if sync is None or not topic:
        return
    fn = getattr(sync, "handover_changed", None) or getattr(sync, "task_ended", None)
    if callable(fn):
        try:
            fn(topic)
        except Exception as exc:  # noqa: BLE001 - handover record is already persisted on disk
            gateway.runtime.log(f"butler ask web notify failed topic={str(topic)[-8:]}: {type(exc).__name__}")


def settle(gateway, job, ctx, record, path, mine, outcome, label) -> None:
    """Not handed on: the record says why (including a failed receipt for web), and the thread tells the owner."""
    now = time.time()
    line = NOT_HANDED[outcome].format(label=label)
    with resource_lock("butler-ask", str(path)):
        current = read_for_write(path) if path.exists() else {}
        receipts = [row for row in current.get("status_receipts") or () if isinstance(row, dict)]
        if not any(row.get("lifecycle") == "failed" and row.get("line") == line for row in receipts):
            receipts.append({"at": now, "lifecycle": "failed", "job": str(record.get("key") or ""), "line": line})
            receipts = receipts[-STATUS_RECEIPTS_KEPT:]
        write_json(path, {**mine, **current, "state": outcome, "lifecycle": "failed", "lifecycle_at": now,
                          "failure_reason": outcome, "status_receipts": receipts}, ensure_ascii=False, indent=2)
    notify_web(gateway, str(record.get("topic_id") or ""))
    gateway.runtime.log(f"butler ask not handed on job=#{record.get('job_id')}: {outcome}")
    tell(gateway, job, ctx, record, outcome, label)


def tell(gateway, job, ctx, record, outcome, label) -> None:
    jctx = context_for_job(ctx, job)
    chat, topic = str(record.get("chat_id") or ""), str(record.get("topic_id") or "")
    line = NOT_HANDED[outcome].format(label=label)
    voice_key = gateway.voice.key("butler-ask-" + outcome, record.get("key") or "")
    if is_lead_topic(ctx.state_dir, topic, chat):
        send_topic_receipt(gateway, Path(ctx.state_dir), job, ctx, topic, chat, line, voice_key, from_lead=True)
        return
    gateway.messenger.send_message(jctx.profile, chat, line, voice_key, voice=gateway.voice,
                                   reply_to_message_id=jctx.reply_to_message_id)


def _question_prior_job(state: Path, record: dict) -> str:
    """Prior job key that asked the question whose owner-answered continuation is ``record``; '' otherwise."""
    mid = str(record.get("message_id") or "")
    if not mid.startswith(ANSWER):
        return ""
    token = mid.removeprefix(ANSWER)
    if not token or "/" in token or token.startswith("."):
        return ""
    if turn_source.of(record) is not None and (
            turn_source.kind(record) != turn_source.ANSWER or turn_source.level(record) != turn_source.LEVEL_OWNER):
        return ""
    question = read_object(state / "questions" / f"{token}.json")
    if not question:
        return ""
    answer_by = question.get("answer_by") if isinstance(question.get("answer_by"), dict) else {}
    if (triage.state(question) == triage.ANSWERED
            or str(question.get("answer_event") or "").startswith("lead-")
            or answer_by.get("party") == "lead"):
        return ""
    return str(question.get("job_key") or "")


def _typed_prior_job(state: Path, record: dict) -> str:
    """Prior job key that ``record`` went on from when it is the owner's own words typed while that turn of the topic
    waited for an answer; '' otherwise. Its record does not name it: that turn's does, ``continued`` with ``resumed_by`` this message
    (app/turns/runs.py _continue_previous, app/clicks/task_controls.py acknowledge_waiting_answer). A turn folded or
    superseded by a newer question (``superseded_question_by``, app/questions/questions.py) names in ``resumed_by`` one
    that did not go on from it; an ``answer-`` continuation is ``_question_prior_job``'s."""
    mid, topic = str(record.get("message_id") or ""), str(record.get("topic_id") or "")
    if not mid or not topic or mid.startswith(ANSWER) or turn_source.level(record) != turn_source.LEVEL_OWNER:
        return ""
    rows = directory_store(records_dir(state)).query(
        lambda row: row.get("resumed_by") == mid and not row.get("superseded_question_by"),
        topic_id=topic, status="continued", readonly=True)
    return str(rows[0][1].get("key") or "") if rows else ""


def handover_chain(state_dir, start_key) -> tuple[str, dict | None, list[tuple[str, dict]]]:
    """Walk back from ``start_key`` through ``retry_of``, owner-answered ``answer-<token>`` continuations and the
    owner's typed replies to a waiting turn (``_typed_prior_job``), bounded and cycle-safe. Returns
    ``("handover", handover_record, chain)`` when the chain reaches a ``handover`` turn, else ``("", None, chain)``
    where ``chain`` is ``[(key, record), ...]`` newest first."""
    state = Path(state_dir)
    current = str(start_key or "")
    seen: set[str] = set()
    chain: list[tuple[str, dict]] = []
    topic, chat = "", ""
    while current and current not in seen and len(seen) < HANDOVER_HOPS:
        seen.add(current)
        rec = find_job_record(state, current)
        if not rec:
            break
        rec_topic = str(rec.get("topic_id") or "")
        rec_chat = str(rec.get("chat_id") or "")
        if topic and rec_topic and rec_topic != topic:
            break
        if chat and rec_chat and rec_chat != chat:
            break
        topic, chat = topic or rec_topic, chat or rec_chat
        rec_key = str(rec.get("key") or current)
        seen.add(rec_key)
        chain.append((rec_key, rec))
        retry_of = str(rec.get("retry_of") or "")
        if retry_of and retry_of not in seen:
            current = retry_of
            continue
        if turn_source.kind(rec) == turn_source.HANDOVER:
            return turn_source.HANDOVER, rec, chain
        prior = _question_prior_job(state, rec) or _typed_prior_job(state, rec)
        current = prior if prior and prior not in seen else ""
    for _, rec in reversed(chain):
        if turn_source.kind(rec) == turn_source.HANDOVER:
            return turn_source.HANDOVER, rec, chain
    return "", None, chain


def taken_member_asks(state_dir, project_id, lead_job_key) -> list[dict]:
    """Structured ``member_ask`` inbox receipts of ``project_id`` taken by ``lead_job_key``, paired with their
    ``butler-asks`` record when present, oldest first. Reads project inbox files directly without importing
    ``app/project/*`` so layer direction stays strictly downward."""
    if not state_dir or not project_id or not lead_job_key:
        return []
    state = Path(state_dir)
    folder = projects.folder(state) / str(project_id) / "inbox"
    try:
        paths = sorted(folder.glob("*.json"))
    except OSError:
        return []
    found = []
    for path in paths:
        item = read_object(path)
        if item.get("kind") != MEMBER_ASK_KIND or item.get("taken_by") != lead_job_key:
            continue
        ask_key = str(item.get("ask_key") or "")
        if not ask_key:
            ask_key = str(item.get("job") or "")
        ask_rec = read_object(ask_record_path(state, ask_key, TARGET_LEAD)) if ask_key else {}
        found.append({"receipt": item, "ask": ask_rec, "ask_key": ask_key})
    found.sort(key=lambda row: (float(row["receipt"].get("at") or 0), str(row["receipt"].get("id") or "")))
    return found


def back_of(state_dir, job_key_str) -> dict:
    """交回: the topic a butler handover turn (or its owner-answered ``answer-`` / retry continuation) OR a project
    lead turn responding to a member topic's ``ask_lead(back=True)`` hands results back to:
    ``{topic, chat, message_id, job_key, job_id, words, ask[, via]}``; ``{}`` otherwise. Project leads asking the
    butler (``from_lead``) still never open ``back_of`` links in phase 1."""
    state = Path(state_dir)
    kind, handover_rec, chain = handover_chain(state, job_key_str)
    if kind == turn_source.HANDOVER and handover_rec is not None:
        origin = turn_source.origin(handover_rec)
        topic, said = origin.get("topic", ""), origin.get("message_id", "")
        asker = find_job_record(state, said) if topic and said else None
        if not asker or str(asker.get("topic_id") or "") != topic:
            return {}
        key = str(asker.get("key") or "")
        mine = read_object(record_path(state, key)) if key else {}
        chat = str(handover_rec.get("chat_id") or "")
        if not chat:
            chat = str(mine.get("chat_id") or "")
        if not mine.get("back") or mine.get("topic_id") != topic or mine.get("from_lead") or is_lead_topic(state, topic, chat):
            return {}
        return {"topic": topic, "chat": chat, "message_id": said,
                "job_key": key, "job_id": int(asker.get("job_id") or 0), "ask": str(mine.get("ask") or ""),
                "words": str(mine.get("owner_words") or "") or owner_words(state, topic, said, key)}
    if not chain:
        return {}
    head_rec = chain[0][1]
    lead_topic = str(head_rec.get("topic_id") or "")
    chat = str(head_rec.get("chat_id") or "")
    if not is_lead_topic(state, lead_topic, chat):
        return {}
    proj = lead_project(state, lead_topic, chat)
    pid = str(proj.get("id") or "")
    if not pid:
        return {}
    for k, _ in chain:
        for row in reversed(taken_member_asks(state, pid, k)):
            receipt, mine, ask_key = row["receipt"], row["ask"], row["ask_key"]
            topic = str(receipt.get("thread") or "")
            if not topic:
                topic = str(mine.get("topic_id") or "")
            said = str(receipt.get("message_id") or "")
            if not said:
                said = str(mine.get("message_id") or "") or ask_key
            if not topic or not ask_key:
                continue
            if not (mine.get("back") is True and mine.get("target") == TARGET_LEAD and mine.get("project_id") == pid):
                continue
            asker = find_job_record(state, ask_key) or find_job_record(state, said) or {}
            if asker and str(asker.get("topic_id") or "") not in ("", topic):
                continue
            use_chat = chat or str(mine.get("chat_id") or "")
            job_id_val = int(asker.get("job_id") or 0)
            if not job_id_val:
                job_id_val = int(mine.get("job_id") or 0)
            return {"topic": topic, "chat": use_chat, "message_id": str(asker.get("message_id") or said),
                    "job_key": ask_key, "job_id": job_id_val,
                    "ask": str(mine.get("ask") or ""),
                    "words": str(mine.get("owner_words") or "") or owner_words(state, topic, said, ask_key),
                    "via": TARGET_LEAD}
    return {}


def opened_topics_for_chain(state_dir, job_keys) -> list[dict]:
    """Topics successfully opened, forked or fed by any job in ``job_keys``, oldest first, deduplicated by topic_id."""
    state = Path(state_dir)
    seen, found = set(), []
    for k in reversed(list(job_keys)):
        for _, row in butler_opened.by_job(state, k):
            if not butler_opened.answered(row):
                continue
            tid = str(butler_opened.topic_of(row) or "")
            if not tid or tid in seen:
                continue
            seen.add(tid)
            data = (row.get("answer") or {}).get("data") or {}
            label = str(data.get("label") or "") or topic_label(state, tid) or tid[:8]
            title = str(row.get("title") or "")
            if not title:
                title = str(load_topic(state, tid).get("title") or "")
            found.append({"topic_id": tid, "label": label, "title": cut(title, 36), "kind": butler_opened.kind_of(row)})
    return found


def waiting_question_info(state_dir, job_key_str) -> dict:
    """Open question card metadata for ``job_key_str``: ``{token, headers}``, or ``{}`` when none."""
    if not state_dir or not job_key_str:
        return {}
    rows = [row for _, row in directory_store(Path(state_dir) / "questions").query(
        status=OPEN_QUESTIONS, where=lambda item: item.get("job_key") == job_key_str)]
    if not rows:
        return {}
    latest = max(rows, key=lambda item: float(item.get("created_at") or 0))
    headers = []
    for q in latest.get("questions") or ():
        if not isinstance(q, dict):
            continue
        raw_head = str(q.get("header") or "").strip()
        if not raw_head:
            raw_head = str(q.get("question") or "").strip()
        head = cut(" ".join(raw_head.split()), 36)
        if head and head not in headers:
            headers.append(head)
    return {"token": str(latest.get("token") or ""), "headers": headers[:3]}


def format_opened_topics(topics: list[dict]) -> str:
    """Short human-readable summary of opened/fed topics: '已开 T14「标题」；已转给 T15'."""
    parts = []
    for item in topics or ():
        label = str(item.get("label") or "")
        title = str(item.get("title") or "")
        named = f"{label}「{title}」" if label and title else label or title
        if not named:
            continue
        verb = "已转给" if item.get("kind") == butler_opened.SEND else "已开"
        parts.append(f"{verb} {named}")
    return "；".join(parts)


def update_lifecycle(state: Path, ask_key: str, topic: str, *, lifecycle: str, job_key_str: str, now: float,
                     receipt_line: str = "", detail: dict | None = None, answer_line: str = "",
                     target: str = TARGET_BUTLER) -> bool:
    """Persist lifecycle state and status receipt onto ``butler-asks/<ask_key>.json`` via ``read_for_write``.
    ``detail`` may carry ``opened_topics``, ``waiting_question`` and ``failure_reason``.
    Returns True if this transition added a new receipt (not already recorded for ``(lifecycle, job_key_str)``)."""
    if not ask_key:
        return False
    info = detail if isinstance(detail, dict) else {}
    opened_topics = info.get("opened_topics")
    waiting_question = info.get("waiting_question")
    failure_reason = str(info.get("failure_reason") or "")
    path = ask_record_path(state, ask_key, target)
    changed = False
    with resource_lock("butler-ask", str(path)):
        if not path.exists():
            return False
        mine = read_for_write(path)
        if not mine or mine.get("topic_id") != topic:
            return False
        if mine.get("lifecycle") == "done" and lifecycle != "done":
            return False
        receipts = [row for row in mine.get("status_receipts") or () if isinstance(row, dict)]
        duplicate = any(row.get("lifecycle") == lifecycle and row.get("job") == job_key_str and row.get("line") == receipt_line
                        for row in receipts)
        if receipt_line and not duplicate:
            receipts.append({"at": now, "lifecycle": lifecycle, "job": job_key_str, "line": receipt_line})
            receipts = receipts[-STATUS_RECEIPTS_KEPT:]
            changed = True
        updated = {**mine, "lifecycle": lifecycle, "lifecycle_at": now, "lifecycle_job": job_key_str,
                   "status_receipts": receipts}
        if opened_topics:
            merged = list(mine.get("opened_topics") or ())
            seen = {str(x.get("topic_id") or "") for x in merged if isinstance(x, dict)}
            for item in opened_topics:
                tid = str(item.get("topic_id") or "")
                if tid and tid not in seen:
                    seen.add(tid)
                    merged.append(item)
            updated["opened_topics"] = merged
        if lifecycle == "waiting_user":
            if waiting_question:
                updated["waiting_question"] = waiting_question
        else:
            updated.pop("waiting_question", None)
        if failure_reason:
            updated["failure_reason"] = cut(failure_reason, 160)
        elif lifecycle == "done":
            updated.pop("failure_reason", None)
        if answer_line:
            if mine.get("answered_by") != job_key_str or mine.get("answered_line") != answer_line:
                changed = True
            updated["answered_at"] = now
            updated["answered_line"] = answer_line
            updated["answered_by"] = job_key_str
        write_json(path, updated, ensure_ascii=False, indent=2)
    return changed


CLOSED_QUESTIONS = frozenset({"cancelled", "superseded", "set_aside"})


class HandoverList(list):
    """Recent handovers shown to a project lead, carrying ``more`` when additional items were omitted."""
    more = 0


def _record_time(record: dict) -> float:
    for field in ("stale_closed_at", "interrupted_at", "cancelled_at", "updated_at", "finished_at"):
        raw = record.get(field)
        if isinstance(raw, (int, float)) and raw > 0:
            return float(raw)
        parsed = epoch_seconds(raw)
        if parsed is not None and parsed > 0:
            return parsed
    return 0.0


def failed_reason(job: dict, target: str = TARGET_BUTLER) -> str:
    """Plain Chinese failure reason for a terminal or unresumed job without exposing internal task-card status_message."""
    if job.get("stale_closed_at"):
        return "长时间未处理，已自动关闭"
    jstatus = str(job.get("status") or "")
    if jstatus == "cancelled":
        return "已取消"
    if jstatus == "interrupted":
        return "中途停住了"
    return "负责人那边这件事没做完" if target == TARGET_LEAD else "管家那边这件事没做完"


def _followup_job(state: Path, current_job: dict, key: str, seen: set[str]) -> dict | None:
    """Return the follow-up job record ``key`` points to when it exists in the same topic/chat and is not in ``seen``."""
    ref = str(key or "").strip()
    if not ref or ref in seen:
        return None
    nxt = find_job_record(state, ref)
    if not nxt:
        return None
    nxt_key = str(nxt.get("key") or ref)
    if nxt_key in seen:
        return None
    cur_topic, nxt_topic = str(current_job.get("topic_id") or ""), str(nxt.get("topic_id") or "")
    cur_chat, nxt_chat = str(current_job.get("chat_id") or ""), str(nxt.get("chat_id") or "")
    if (cur_topic and nxt_topic and nxt_topic != cur_topic) or (cur_chat and nxt_chat and nxt_chat != cur_chat):
        return None
    return nxt


def _question_close_reason(qrec: dict) -> str:
    qstatus = str(qrec.get("status") or "")
    if qstatus == "superseded":
        return "确认问题已被后续问题收起"
    if qstatus == "set_aside":
        return "用户已选择暂不处理"
    if str(qrec.get("cancel_reason") or "").strip() == "stale":
        return "长时间未回答已关闭"
    return "确认问题已关闭"


def _closed_question_info(state: Path, token: str, job_key_str: str) -> tuple[bool, str, float]:
    """Return ``(closed, reason, closed_at)`` when the question card(s) of a waiting turn are closed/superseded."""
    if token and "/" not in token and not token.startswith("."):
        qpath = state / "questions" / f"{token}.json"
        if qpath.exists():
            qrec = read_object(qpath)
            qstatus = str(qrec.get("status") or "")
            if qstatus in CLOSED_QUESTIONS:
                return True, _question_close_reason(qrec), _record_time(qrec)
            return False, "", 0.0
    if not job_key_str:
        return False, "", 0.0
    rows = [row for _, row in directory_store(state / "questions").query(
        where=lambda item: item.get("job_key") == job_key_str)]
    if not rows:
        return False, "", 0.0
    if any(str(row.get("status") or "pending") in OPEN_QUESTIONS | {"answered"} for row in rows):
        return False, "", 0.0
    latest = max(rows, key=lambda item: (_record_time(item), float(item.get("created_at") or 0)))
    return True, _question_close_reason(latest), _record_time(latest)


def live_lifecycle(state_dir, record: dict, with_opened: bool = True) -> tuple[str, dict]:
    """Derive current live lifecycle ``(phase, detail)`` of a ``butler-asks`` record without writing anything:
    ``phase`` is one of ``queued``, ``running``, ``waiting_user``, ``done``, ``failed``; ``detail`` carries
    ``headers`` (when waiting_user), ``opened`` (list of opened topic dicts), ``reason`` (when failed), and
    optional ``closed_at`` / ``terminal_job`` when an in-flight waiting turn ended without a final sync.
    ``with_opened=False``: the phase alone matters (live_receipt, on every web sync look), so a finished turn's
    opened topics are not walked out of main-thread/opened/ and ``opened`` stays what the record saved."""
    state = Path(state_dir)
    if str(record.get("state") or "") != "sent":
        reason = str(record.get("failure_reason") or "")
        if not reason:
            reason = str(record.get("state") or "未送达")
        return "failed", {"reason": reason}
    saved = str(record.get("lifecycle") or "")
    target = str(record.get("target") or TARGET_BUTLER)
    opened = [row for row in record.get("opened_topics") or () if isinstance(row, dict)]
    if saved == "done" or record.get("answered_line"):
        if with_opened and not opened and record.get("lifecycle_job"):
            _, _, chain = handover_chain(state, record.get("lifecycle_job"))
            opened = opened_topics_for_chain(state, [k for k, _ in chain])
        return "done", {"opened": opened}
    if saved == "failed":
        return "failed", {"reason": str(record.get("failure_reason") or "未完成"), "opened": opened}
    saved_wq = record.get("waiting_question") if isinstance(record.get("waiting_question"), dict) else {}
    saved_job = str(record.get("lifecycle_job") or "")
    cur_key = saved_job if saved_job else str(record.get("butler_job") or "")
    seen: set[str] = set()
    walked: list[str] = []
    for _ in range(HANDOVER_HOPS):
        if cur_key in seen:
            break
        if cur_key:
            seen.add(cur_key)
        job = find_job_record(state, cur_key) if cur_key else None
        if not job:
            if saved == "waiting_user" and len(seen) <= 1:
                token = str(saved_wq.get("token") or "")
                if token and (ANSWER + token) not in seen and find_job_record(state, ANSWER + token):
                    cur_key = ANSWER + token
                    continue
                closed, close_reason, close_at = _closed_question_info(state, token, cur_key)
                if closed:
                    return "failed", {"reason": close_reason, "opened": opened,
                                      "closed_at": close_at, "terminal_job": cur_key}
                return "waiting_user", {"headers": list(saved_wq.get("headers") or ()),
                                        "token": token, "opened": opened}
            return "queued", {"opened": opened}
        job_k = str(job.get("key") or cur_key)
        seen.add(job_k)
        walked.append(job_k)
        jstatus = str(job.get("status") or "")
        if jstatus == "queued":
            return "queued", {"opened": opened}
        if jstatus in ("running", "cancel_requested"):
            return "running", {"opened": opened}
        if jstatus == "done":
            if not with_opened:
                return "done", {"opened": opened, "closed_at": _record_time(job), "terminal_job": job_k}
            _, _, chain = handover_chain(state, job_k)
            keys = list(dict.fromkeys([*(k for k, _ in chain), *reversed(walked)]))
            return "done", {"opened": opened_topics_for_chain(state, keys) or opened,
                            "closed_at": _record_time(job), "terminal_job": job_k}
        if jstatus in FAILED_STATUSES:
            retried_by = str(job.get("retried_by") or "")
            nxt = _followup_job(state, job, retried_by, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or retried_by)
                continue
            if retry_pending(job, include_queued=True) or retry_queued(job):
                return "queued", {"opened": opened}
            return "failed", {"reason": failed_reason(job, target), "opened": opened,
                              "closed_at": _record_time(job), "terminal_job": job_k}
        if jstatus == "continued":
            # Follow any valid resumed_by job before checking whether the prior turn's question card closed:
            # a direct user reply transitions the prior turn to continued and may close/fold its card while
            # the new turn continues handling the handover.
            resumed = str(job.get("resumed_by") or "").strip()
            nxt = _followup_job(state, job, resumed, seen)
            if nxt is not None:
                cur_key = str(nxt.get("key") or resumed)
                continue
            if resumed.startswith(ANSWER) and resumed not in seen:
                token = resumed.removeprefix(ANSWER)
                qpath = (state / "questions" / f"{token}.json"
                         if token and "/" not in token and not token.startswith(".") else None)
                if qpath is not None and qpath.exists() and read_object(qpath).get("status") == "answered":
                    return "queued", {"opened": opened}
            token = str(saved_wq.get("token") or "") if job_k == saved_job else ""
            closed, close_reason, close_at = _closed_question_info(state, token, job_k)
            return "failed", {"reason": close_reason if closed else failed_reason(job, target),
                              "opened": opened, "closed_at": close_at or _record_time(job),
                              "terminal_job": job_k}
        if jstatus == "waiting_user":
            wq = waiting_question_info(state, job_k)
            token = str(wq.get("token") or "")
            if not token and job_k == saved_job:
                token = str(saved_wq.get("token") or "")
            if token:
                nxt = _followup_job(state, job, ANSWER + token, seen)
                if nxt is not None:
                    cur_key = str(nxt.get("key") or (ANSWER + token))
                    continue
            closed, close_reason, close_at = _closed_question_info(state, token, job_k)
            if closed:
                return "failed", {"reason": close_reason, "opened": opened,
                                  "closed_at": close_at or _record_time(job), "terminal_job": job_k}
            headers = list(wq.get("headers") or ())
            if not headers and job_k == saved_job:
                headers = list(saved_wq.get("headers") or ())
            return "waiting_user", {"headers": headers, "token": token, "opened": opened}
        return "queued", {"opened": opened}
    return "queued", {"opened": opened}


def _lead_inbox_job(state: Path, record: dict) -> str:
    """Job key of the project lead turn that took a ``member_ask`` inbox receipt; '' while still queued."""
    pid = str(record.get("project_id") or "")
    rid = str(record.get("receipt_id") or "")
    if not pid or not rid or "/" in pid or "/" in rid or rid.startswith("."):
        return ""
    inbox_file = projects.folder(state) / pid / "inbox" / f"{rid}.json"
    if not inbox_file.exists():
        return ""
    return str(read_object(inbox_file).get("taken_by") or "")


def live_receipt(state_dir, record: dict, now: float | None = None, *,
                 done_jobs: set | None = None) -> tuple[float, str, str] | None:
    """Live in-flight ``(at, line, phase)`` for a recent handover still queued or running; None once settled
    or for legacy records without lifecycle tracking whose backing job is no longer active.
    Called for every record on every web sync look: it walks only the record's own job chain (never
    main-thread/opened/). ``done_jobs``: the caller's set of start jobs whose chain already ended done (a done
    turn stays done), filled here and skipped without a read the next time."""
    if not state_dir or not isinstance(record, dict) or str(record.get("state") or "") != "sent":
        return None
    saved = str(record.get("lifecycle") or "")
    if saved in ("done", "failed", "skipped") or record.get("answered_line"):
        return None
    now = time.time() if now is None else now
    at = 0.0
    for field in ("lifecycle_at", "sent_at", "at"):
        raw = record.get(field)
        if isinstance(raw, (int, float)) and raw > 0:
            at = float(raw)
            break
    if at <= 0 or now - at > SAME_DAYS * 86400:
        return None
    state = Path(state_dir)
    target = str(record.get("target") or TARGET_BUTLER)
    topic = str(record.get("topic_id") or "")
    chat = str(record.get("chat_id") or "")
    ask_text = cut(" ".join(str(record.get("ask") or "").split()), 80) or "转交事项"
    if target == TARGET_LEAD:
        if saved not in ("queued", "running", "waiting_user"):
            return None
        lead_job = str(record.get("lifecycle_job") or "") or _lead_inbox_job(state, record)
        if lead_job and done_jobs is not None and lead_job in done_jobs:
            return None
        if lead_job:
            phase, _ = live_lifecycle(state, {**record, "lifecycle_job": lead_job}, with_opened=False)
            if phase == "done" and done_jobs is not None:
                done_jobs.add(lead_job)
        elif saved == "queued":
            pid = str(record.get("project_id") or "")
            rid = str(record.get("receipt_id") or "")
            inbox_ok = bool(pid and rid and (projects.folder(state) / pid / "inbox" / f"{rid}.json").exists())
            phase = "queued" if inbox_ok else ""
        else:
            phase = ""
        if phase not in ("queued", "running"):
            return None
        pname = cut(" ".join(str(record.get("project_name") or "").split()), projects.NAME_CHARS) or "专项"
        label = asker_label(state, topic, chat)
        line = (LEAD_RUNNING_LINE.format(project_name=pname, label=label, ask=ask_text) if phase == "running"
                else LEAD_QUEUED_LINE.format(project_name=pname, ask=ask_text))
        return at, line, phase
    # Butler target: avoid turning old pre-lifecycle records with missing/purged jobs into phantom queued lines.
    cur_key = str(record.get("lifecycle_job") or "") or str(record.get("butler_job") or "")
    if cur_key and done_jobs is not None and cur_key in done_jobs:
        return None
    if not saved and not (cur_key and find_job_record(state, cur_key)):
        return None
    phase, _ = live_lifecycle(state, record, with_opened=False)
    if phase == "done" and cur_key and done_jobs is not None:
        done_jobs.add(cur_key)
    if phase == "queued" and cur_key and find_job_record(state, cur_key) is None and now - at > 3600:
        return None
    if phase not in ("queued", "running"):
        return None
    label = asker_label(state, topic, chat)
    line = (BUTLER_RUNNING_LINE.format(label=label, ask=ask_text) if phase == "running"
            else BUTLER_QUEUED_LINE.format(ask=ask_text))
    return at, line, phase


def project_handovers(state_dir, project_record: dict, now: float | None = None, limit: int = 6) -> HandoverList:
    """Active (queued / running / waiting_user) and recent (within 24h) butler handovers belonging to ``project_record``
    (originated by its lead or any of its member topics), newest first, for surfacing in the project lead's state pack."""
    if not state_dir or not isinstance(project_record, dict) or not enabled():
        return HandoverList()
    state = Path(state_dir)
    pid = str(project_record.get("id") or "")
    lead_topic = str(project_record.get("lead_topic_id") or "")
    members = {str(t) for t in project_record.get("threads") or () if isinstance(t, str)}
    if not pid:
        return HandoverList()
    now = time.time() if now is None else now
    try:
        paths = list((state / FOLDER).glob("*.json"))
    except OSError:
        return HandoverList()
    found = []
    for path in paths:
        rec = read_object(path)
        if not rec or str(rec.get("target") or TARGET_BUTLER) != TARGET_BUTLER:
            continue
        if str(rec.get("state") or "") != "sent":
            continue
        topic = str(rec.get("topic_id") or "")
        belongs = (str(rec.get("project_id") or "") == pid
                   or str(rec.get("member_project_id") or "") == pid
                   or (lead_topic and topic == lead_topic)
                   or (topic and topic in members))
        if not belongs:
            continue
        at = float(rec.get("at") or 0)
        if now - at > SAME_DAYS * 86400:
            continue
        phase, detail = live_lifecycle(state, rec)
        updated = float(rec.get("lifecycle_at") or 0)
        if not updated:
            updated = float(rec.get("answered_at") or 0)
        if not updated:
            updated = at
        closed_at = float(detail.get("closed_at") or 0)
        if closed_at > updated:
            updated = closed_at
        if phase in ("done", "failed") and now - updated > HANDOVER_RECENT_SECONDS:
            continue
        source = "负责人" if rec.get("from_lead") or topic == lead_topic else (topic_label(state, topic) or topic[:8])
        found.append({
            "at": at, "updated_at": updated, "source": source, "topic_id": topic,
            "ask": cut(str(rec.get("ask") or ""), 60), "phase": phase, "detail": detail,
            "back": bool(rec.get("back")),
        })
    found.sort(key=lambda row: (0 if row["phase"] in ("waiting_user", "running", "queued") else 1, -row["updated_at"]))
    shown = HandoverList(found[:limit])
    shown.more = max(0, len(found) - len(shown))
    return shown


def send_topic_receipt(gateway, state: Path, job, ctx, topic: str, chat: str, line: str, voice_key: str,
                       *, from_lead: bool = False) -> None:
    """Deliver a one-line status or answer receipt to ``topic``'s Feishu thread without writing history or inbox."""
    root, same_chat = reply_root(state, topic, chat)
    if not same_chat or not root:
        return
    jctx = context_for_job(ctx, job) if job is not None else ctx
    send_kwargs = {"voice": gateway.voice, "reply_to_message_id": root}
    if from_lead:
        def on_sent(message):
            remember_topic_message(state, topic, chat, message)
            route_message(state, chat, message, topic, holder=topic)
        send_kwargs["on_sent"] = on_sent
    gateway.messenger.send_message(jctx.profile, chat, line, voice_key, **send_kwargs)


def reconcile_waiting(gateway, ctx, *, target_job: str = "", target: str = "") -> int:
    """Settle recent ``butler-asks`` records still saved as ``waiting_user`` whose live chain has ended: silently
    persist ``done`` when a follow-up turn finished it, or persist ``failed`` and post one closing receipt to the
    asking topic when the turn was cancelled, interrupted, failed, or its question card closed without a follow-up."""
    if getattr(gateway.runtime, "in_runner", False) or not projects.enabled():
        return 0
    state = Path(ctx.state_dir)
    try:
        paths = sorted((state / FOLDER).glob("*.json"))
    except OSError:
        return 0
    settled = 0
    now = time.time()
    cutoff = now - SAME_DAYS * 86400
    for path in paths:
        if not target_job:
            try:
                if path.stat().st_mtime < cutoff:
                    continue
            except OSError:
                continue
        rec = read_object(path)
        if not rec or str(rec.get("state") or "") != "sent" or str(rec.get("lifecycle") or "") != "waiting_user":
            continue
        if not target_job:
            rec_at = max(float(rec.get("lifecycle_at") or 0), float(rec.get("at") or 0))
            if rec_at and rec_at < cutoff:
                continue
        rec_target = str(rec.get("target") or TARGET_BUTLER)
        if target and rec_target != target:
            continue
        lifecycle_job = str(rec.get("lifecycle_job") or "")
        phase, detail = live_lifecycle(state, rec)
        if phase not in ("done", "failed"):
            continue
        terminal_job = str(detail.get("terminal_job") or lifecycle_job)
        if target_job and target_job not in (lifecycle_job, terminal_job):
            continue
        ask_key = str(rec.get("job_key") or "")
        topic = str(rec.get("topic_id") or "")
        chat = str(rec.get("chat_id") or "")
        if not ask_key or not topic or not chat:
            continue
        if phase == "done":
            update_lifecycle(
                state, ask_key, topic, lifecycle="done", job_key_str=terminal_job, now=now,
                detail={"opened_topics": detail.get("opened")}, target=rec_target,
            )
            notify_web(gateway, topic)
            settled += 1
            continue
        label = asker_label(state, topic, chat)
        reason = cut(" ".join(str(detail.get("reason") or "已关闭").split()), 120) or "已关闭"
        if rec_target == TARGET_LEAD:
            pname = cut(" ".join(str(rec.get("project_name") or "").split()), projects.NAME_CHARS) or "专项"
            line = LEAD_FAILED_LINE.format(project_name=pname, label=label, text=reason)
            voice_key = gateway.voice.key("lead-ask-closed", f"{ask_key[:16]}-{terminal_job[:16]}")
            from_lead = False
        else:
            line = FAILED_LINE.format(label=label, text=reason)
            voice_key = gateway.voice.key("butler-closed", f"{ask_key[:16]}-{terminal_job[:16]}")
            from_lead = is_lead_topic(state, topic, chat)
        changed = update_lifecycle(
            state, ask_key, topic, lifecycle="failed", job_key_str=terminal_job, now=now,
            receipt_line=line, detail={"opened_topics": detail.get("opened"), "failure_reason": reason},
            target=rec_target,
        )
        if changed:
            notify_web(gateway, topic)
            send_topic_receipt(gateway, state, None, ctx, topic, chat, line, voice_key, from_lead=from_lead)
            settled += 1
    return settled


def answered(gateway, job, ctx) -> None:
    """After a butler turn on a topic's or project lead's ask (direct ``handover`` OR its owner-answered ``answer-`` /
    typed / retry continuation, ``handover_chain``) reaches ``waiting_user``, ``done`` (authorized), or terminal
    failure: sync lifecycle state onto the asking turn's ``butler-asks`` record (for web timeline & owning project
    visibility) and send a one-line receipt to the asking topic's or lead's thread, once: a call again for the same
    turn and state records no new receipt (``update_lifecycle``) and sends none, as ``reconcile_waiting``. Never writes
    to project inbox or history.jsonl (zero re-wake)."""
    if getattr(gateway.runtime, "in_runner", False) or not enabled():
        return
    should_reconcile = False
    try:
        state = Path(ctx.state_dir)
        current_id = str(getattr(job, "message_id", "") or "")
        record = find_job_record(state, current_id) or {}
        if not record:
            return
        cur_topic = str(record.get("topic_id") or "")
        cur_chat = str(record.get("chat_id") or "")
        should_reconcile = bool(cur_topic and butler.is_butler_topic(cur_topic, cur_chat)
                                and not is_lead_topic(state, cur_topic, cur_chat))
        current_key = str(record.get("key") or job_key(current_id, getattr(job, "job_id", 0)))
        kind, handover_rec, chain = handover_chain(state, current_key)
        if kind != turn_source.HANDOVER or handover_rec is None:
            return
        origin = turn_source.origin(handover_rec)
        topic, said = origin.get("topic", ""), origin.get("message_id", "")
        chat = str(handover_rec.get("chat_id") or "")
        if not chat:
            chat = str(record.get("chat_id") or "")
        root, same_chat = reply_root(state, topic, chat)
        if not same_chat:
            return
        from_lead = is_lead_topic(state, topic, chat)
        if not root and not from_lead:
            return
        asker = find_job_record(state, said) if topic and said else None
        ask_key = str((asker or {}).get("key") or "")
        mine = read_object(record_path(state, ask_key)) if ask_key else {}
        handover_key = str(handover_rec.get("key") or "")
        status = str(record.get("status") or "")
        if mine:
            if mine.get("butler_job") and mine.get("butler_job") != handover_key:
                return  # Unrelated/duplicate job record referencing the same origin.
            if mine.get("lifecycle") == "done" and status != "done":
                return  # Already settled as done.
        label = asker_label(state, topic, chat)
        now = time.time()
        chain_keys = [k for k, _ in chain]
        opened = opened_topics_for_chain(state, chain_keys)

        if status == "waiting_user":
            wq = waiting_question_info(state, current_key)
            heads = "；".join(wq.get("headers") or ())
            line = (WAITING_LINE.format(label=label, text=cut(heads, 120)) if heads
                    else WAITING_PLAIN.format(label=label))
            fresh = update_lifecycle(state, ask_key, topic, lifecycle="waiting_user", job_key_str=current_key, now=now,
                                     receipt_line=line, detail={"opened_topics": opened, "waiting_question": wq})
            notify_web(gateway, topic)
            if fresh or not mine:
                send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                                   gateway.voice.key("butler-waiting", current_key), from_lead=from_lead)
            return

        if status == "done" and record.get("verified_reply_authorized"):
            text = saved_reply(gateway, record)
            if not text and opened:
                text = format_opened_topics(opened)
            if not text:
                return
            line = ANSWERED_LINE.format(label=label, text=receipt_text(text))
            fresh = update_lifecycle(state, ask_key, topic, lifecycle="done", job_key_str=current_key, now=now,
                                     receipt_line=line, detail={"opened_topics": opened}, answer_line=line)
            notify_web(gateway, topic)
            if fresh or not mine:
                send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                                   gateway.voice.key("butler-answered", current_key), from_lead=from_lead)
            return

        if status in FAILED_STATUSES:
            if retry_pending(record, include_queued=True) or retry_queued(record) or record.get("retried_by"):
                return
            reason = failed_reason(record, TARGET_BUTLER)
            line = FAILED_LINE.format(label=label, text=reason)
            fresh = update_lifecycle(state, ask_key, topic, lifecycle="failed", job_key_str=current_key, now=now,
                                     receipt_line=line, detail={"opened_topics": opened, "failure_reason": reason})
            notify_web(gateway, topic)
            if fresh or not mine:
                send_topic_receipt(gateway, state, job, ctx, topic, chat, line,
                                   gateway.voice.key("butler-failed", current_key), from_lead=from_lead)
    except Exception as exc:  # noqa: BLE001 - the top level has the answer all the same
        gateway.runtime.log(f"butler ask answer not told job=#{getattr(job, 'job_id', '?')}: "
                            f"{type(exc).__name__}: {str(exc)[:160]}")
    finally:
        if should_reconcile:
            try:
                reconcile_waiting(gateway, ctx, target=TARGET_BUTLER)
            except Exception as exc:  # noqa: BLE001 - reconcile stays isolated from turn ending
                gateway.runtime.log(f"butler ask reconcile failed job=#{getattr(job, 'job_id', '?')}: "
                                    f"{type(exc).__name__}: {cut(str(exc), 160)}")


def receipt_text(text) -> str:
    """A reply's words as its receipt says them (``ANSWERED_LINE``, ``LEAD_ANSWERED_LINE``): its lines kept (core/text.py kept_lines), cut to
    ANSWERED_CHARS with "…" at the end. The page draws a receipt as Markdown and Feishu keeps its line breaks: a reply's list put on
    one line read "修复。 - 刚上线的… - 已把…"."""
    text = kept_lines(text)
    return text if len(text) <= ANSWERED_CHARS else text[:ANSWERED_CHARS - 1].rstrip() + "…"


def saved_reply(gateway, record) -> str:
    """The saved, authorized reply of the job ``record`` (rule 5: core/saved_results.py), '' when there is none to use."""
    from covey.core.jobs import context_for_record, harness_of
    from covey.core.saved_results import load_authorized_reply

    app = gateway.topics.apps.get(harness_of(record, ""))
    if app is None:
        return ""
    try:
        target = context_for_record(app.harness.context, record, reply_to="")
        reply, _ = load_authorized_reply(target, record, app.harness.spec.name, str(record.get("chat_id") or ""))
    except (OSError, ValueError, KeyError):
        return ""
    return str(getattr(reply, "text", "") or "")
