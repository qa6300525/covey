"""话题转交管家 (docs/architecture.md 话题转交管家, docs/projects.md 在话题里说开专项, COVEY_PROJECTS=1 with the butler on):
what the owner asks of a topic that only the butler can do (open a project, put this topic into one, open another topic,
hand something to another topic) goes from the topic to the butler, so he does not say it again at the top level. The
butler sees every project and topic (its snapshot, projects_list), so it, not the topic, judges whether a project for it is
there already.

- The rule (``RULE``, ``offered``; app/runs.py puts it after the checkpoint file): in the owner's own turn (``direct``: his
  Feishu message or his words from the web page, his by rule 11's ``owner_turn``; not a hand-on of the butler's or a lead's,
  a wake-up, a revisit, an answer's continuation, an automatic retry, a 协作 turn) of an ordinary topic or a project's
  topic in a chat with a butler; not the butler's family (its leads too), not a 代答 topic. The topic writes
  ``ask_butler`` ({ask, why}, ``wanted``) into its checkpoint and says in its reply that it is handed on.
- Handed on (``collect``, the Bridge once the turn's runner is gone: app/detached.py after_job, never in a task runner,
  which queues no job): a turn that ended well (done or waiting_user, its reply authorized: rule 5) with ``ask_butler``
  is handed on once (its record <state>/butler-asks/<key>.json is written before anything is sent, rule 1; the same
  words of the same topic within SAME_DAYS days are not handed again, a later turn copying its checkpoint): a text
  message of the bot's at the top level of the chat (``message_text``: "↪ T12 转给管家", the owner's words in the topic,
  the topic's reading of them), then a turn of the butler's on that message, queued (never a 补充 of a running one) with
  the turn source ``handover`` (core/turn_source.py: the owner asserted it, the Bridge recorded it, its origin the topic
  and the owner's message). The butler answers it as any of his turns (its rule: app/prompts.py ASKED_RULE), its answer
  under that message, and one line of it in the topic's thread (``answered``: seen where it was asked, T1142).
- 交回 (T1142, with 协作 on): an ask with ``"back": true`` (``BACK_RULE``) wants the result of what the butler opens or hands
  on: its record keeps ``back``, the butler's model is told it goes back by itself (``BACK_NOTE``), and the topics the
  butler's turn opens or hands it to are linked to the asking topic (``back_of``; app/butler_topics.py link_back,
  app/collab_flow.py hand_back), whose next turn goes on with their result.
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
import re
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app import project_lead
from covey.app.butler_handoff import asked
from covey.core import butler, projects, turn_source
from covey.core.attachments import message_words
from covey.core.checkpoint import SUMMARY_CHARS, read_checkpoint, turn_summary
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import context_for_job, find_job_record, job_field
from covey.core.locks import resource_lock, topic_lock
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_file, topic_files, topic_label
from covey.core.web_sync import PREFIX as WEB_PREFIX

FIELD = "ask_butler"
LEAD_FIELD = "ask_lead"
FOLDER = "butler-asks"
LEAD_RECEIPT_PREFIX = project_lead.LEAD_RECEIPT_PREFIX
ASK_CHARS, WHY_CHARS, WORDS_CHARS = 400, 120, 200
TARGETS_MAX = 8
ENDED_WELL = ("done", "waiting_user")
DIRECT = ("om_", WEB_PREFIX)  # The message ids of the owner's own words the Bridge took in: Feishu's, the web page's.
SAME_DAYS = 7
# Put after the checkpoint file in the owner's own turns of a topic (app/runs.py ``_ask_note``), only where ``offered``.
RULE = ("要管家办的事：主人这一轮要的事只有管家能办（开专项、把这个话题收进某个专项、另开一个话题、交给别的话题）时，"
        "不要请他再去对管家说一遍：在检查点写 ask_butler：{\"ask\":\"要管家办什么，用主人的说法写清楚：专项名、目标、"
        "要收进的话题（这个话题算一个）\",\"why\":\"一句：为什么要管家办\"}，回复里说这件事交给管家了。"
        "本轮结束后 Bridge 把它连同主人这一轮的原话交给管家；管家看得到全部专项和话题，"
        "开新专项还是归进已有的由它判断，你不用猜有哪些专项。主人只是问要不要开、或这件事你自己能做，就不写。")
# Put instead of RULE when the topic is a verified member of an open project (``rule_for``): same-project coordination
# goes silently to this project's lead via ``ask_lead``; cross-project or butler-only actions keep ``ask_butler``.
LEAD_RULE = (
    "同专项协调与转交：本话题属于专项「{project}」。\n"
    "- 同专项协调（写 ask_lead，不要写 ask_butler 转管家）：主人这一轮要求协调本专项内的事（例如通知或派活本专项其他话题、"
    "在本专项内新开子话题、调整本专项分工/进度/收尾）时，在检查点写 ask_lead："
    "{{\"ask\":\"要本专项负责人协调什么，写清目标话题、任务上下文与主人要求\",\"why\":\"一句原因\",\"targets\":[\"T407\"]}}"
    "（targets 可选，填涉及的同专项目标话题 T 号），回复里说明已交给本专项负责人协调。"
    "本轮结束后 Bridge 核实归属，静默送入本专项负责人收件箱并唤醒，由负责人决定如何派活（不经管家、不发顶层转交消息）。\n"
    "- 只读咨询：如果只是向别的话题只读查情况或请教意见，且带着“请别的话题帮忙”那条，继续用 collab_ask。\n"
    "- 跨专项或管家专属（写 ask_butler）：只有当主人要求开新专项、把话题移出或移入其他专项、交给其他专项或专项外普通话题、"
    "或另开独立普通话题时，才写 ask_butler：{{\"ask\":\"要管家办什么，用主人的说法写清楚\",\"why\":\"一句原因\"}}，"
    "回复里说这件事交给管家了。同专项协调与跨专项转交二选一，不要同时写；主人只是讨论、或你自己能做的，都不写。"
)
# Added to RULE with 协作 on (core/turn_source.py enabled): ``back`` asks that the topics the butler opens or hands it to
# give their result back here (交回, app/collab_flow.py hand_back), so the topic goes on with it itself (T1142).
BACK_RULE = ("要别的话题做完把结论交回这里时（换一家模型另开一个话题来做或审、请别的话题查清楚），ask_butler 里再加 "
             "\"back\":true：管家开话题或交给它之后，Bridge 等它做完把结论交回这个话题，你接着做、合起来交给主人；"
             "回复里说做完会交回这里，不用让主人去别处找。")
LEAD_BACK_RULE = ("要被协调的话题做完把结论交回这里时，在 ask_lead（同专项）或 ask_butler（跨专项/普通话题）里再加 "
                  "\"back\":true：负责人或管家派活后，Bridge 等目标做完把结论交回这个话题，你接着合起来交给主人；"
                  "回复里说做完会交回这里，不用让主人去别处找。")
# What the butler's model reads of an ask with ``back`` (``butler_prompt``), with 协作 on.
BACK_NOTE = ("{label} 要这件事做完把结论交回它：你照常开话题或交给已有话题，那个话题做完 Bridge 会把结论交回 {label}，"
             "它接着合起来交给主人；你不用转述，也不用等。")
# The butler's answer to a topic's ask, one line in that topic's thread (``answered``): what became of it is seen where it
# was asked, not only at the top level.
ANSWERED_LINE = "↩ 管家回复（{label} 转的事）：{text}"
ANSWERED_CHARS = 300
HEAD = "↪ {label} 转给管家"  # The message's first line, as the butler's rule names it.
NOT_HANDED = {
    "no_butler": "⚠️ 这件事没能交给管家：管家现在没有开（或它的 Harness 不可用）。请直接在私聊里对管家说。",
    "failed": "⚠️ 这件事没能交给管家：消息没发出去。请直接在私聊里对管家说。",
    "uncertain": "⚠️ 交给管家的消息可能没发出去：私聊里没看到“↪ {label} 转给管家”的话，请直接对管家说。",
    "not_queued": "⚠️ “↪ {label} 转给管家”那条消息发出去了，但管家的这一轮没排上。请引用那条消息对管家再说一遍。",
    "retry": "⚠️ 这一轮是自动重试，要转交的协调请求没有发出（只有你亲自发的那一轮才转）。请直接说明。",
    "lead_uncertain": "⚠️ 交给专项负责人的协调请求状态未确认（未重复发送，也未再转管家）。请到专项里确认负责人是否已收到。",
    "lead_paused": "⚠️ 专项「{project}」当前处于暂停状态（{why}），协调请求已留在收件箱但不会自动唤醒负责人；恢复专项后负责人会处理。",
    "lead_unavailable": "⚠️ 这件事没能交给专项负责人：当前专项已结束、过期或不可用。如需继续请直接在私聊里对管家说。",
    "membership_changed": "⚠️ 本话题的专项归属在执行期间已变更，协调请求未自动转交，请直接对当前负责人或管家说明。",
}
# Strict topic-number token in prose: uppercase T<digits> not embedded in paths/identifiers like t404_handoff_manifest.
PROSE_TOPIC_RE = re.compile(r"(?<![A-Za-z0-9_/\-.])T(\d+)(?![A-Za-z0-9_\-.])")
TARGET_TOKEN_RE = re.compile(r"^[Tt]?(\d+)$")
HEX_TOPIC_RE = re.compile(r"^[0-9a-f]{16,128}$")
BUTLER_ONLY_RE = re.compile(
    r"(?:(?:新?开|新建|创建|转成|拆成|独立成|合并)[^\n，。；、]{0,6}专项)"
    r"|(?:(?:移出|移入|移到|移去|收进|归进|放入|放到)[^\n，。；、]{0,12}专项)"
    r"|不要专项|降为普通话题|退出专项|幕僚长"
    r"|(?:(?:新?开|另开)[^\n，。；、]{0,8}普通话题)"
)
SAME_LEAD_HINT_RE = re.compile(r"(?:本专项|这个专项|该专项|当前专项)[^\n，。；、]{0,8}(?:负责人|内|里)")


def enabled() -> bool:
    """Whether a topic may hand work to the butler: COVEY_PROJECTS=1 and the butler on (core/butler.py enabled)."""
    return projects.enabled() and butler.enabled()


def rule() -> str:
    """The rule a turn ``offered`` it carries: ``RULE``, and with 协作 on, ``BACK_RULE`` after it (交回)."""
    return RULE + (BACK_RULE if turn_source.enabled() else "")


def member_project(state_dir, topic_id, chat_id="") -> dict | None:
    """Verified project record when ``topic_id`` is a member topic whose ``topic.json`` and project ``threads`` agree
    (and whose lead topic belongs to that chat). Returns None for ordinary topics or inconsistent membership."""
    if not projects.enabled() or not state_dir or not topic_id:
        return None
    state = Path(state_dir)
    found = projects.topic_project(state, str(topic_id))
    if found is None or found.role != projects.MEMBER:
        return None
    record = projects.read_record(state, found.id)
    if not record:
        return None
    proj_chat = str(record.get("chat_id") or "")
    if chat_id and proj_chat and proj_chat != str(chat_id):
        return None
    if topic_id not in (record.get("threads") or ()):
        return None
    lead = str(record.get("lead_topic_id") or "")
    if not lead or not projects.is_lead_topic(state, lead, chat_id or proj_chat):
        return None
    return record


def rule_for(state_dir, topic_id, chat_id="") -> str:
    """The prompt rule for ``topic_id``: same-project coordination rule (``LEAD_RULE``) when ``topic_id`` is an open
    member of a project, else the ordinary butler handover ``rule()``."""
    proj = member_project(state_dir, topic_id, chat_id)
    if proj is not None and not proj.get("expired") and projects.state_of(proj) != projects.CANCELLED:
        name = cut(" ".join(str(proj.get("name") or "").split()), 40) or "当前专项"
        return LEAD_RULE.format(project=name) + (("\n" + LEAD_BACK_RULE) if turn_source.enabled() else "")
    return rule()


def retried(job) -> bool:
    """Whether ``job`` (a job or its record) is an automatic retry: of a limit or a fault (app/auto_retry.py counts it), or
    after a safety refusal (app/policy_retry.py)."""
    from covey.app.auto_retry import COUNTS

    return bool(job_field(job, "policy_retry")) or any(int(job_field(job, name) or 0) > 0 for name in COUNTS)


def direct(job, access) -> bool:
    """Whether ``job`` (a job or its record) is the owner's own words to the topic: started by his Feishu message or his
    words from the web page (not the butler's or a lead's hand-on, a wake-up, a revisit, an answer's continuation), of a
    source whose words are his as before (no 协作 turn), not an automatic retry, and his (app/access.py owner_turn)."""
    return (str(job_field(job, "message_id") or "").startswith(DIRECT)
            and turn_source.kind(job) in (turn_source.LEGACY, turn_source.OWNER) and not retried(job)
            and bool(access.owner_turn(str(job_field(job, "chat_id") or ""), str(job_field(job, "sender_id") or ""))))


def topic_ok(state_dir, topic_id, chat_id, access) -> bool:
    """Whether ``topic_id`` may hand on: an ordinary topic or a project's topic of a chat with a butler; not the butler's
    family (a lead is of it), not a 代答 topic."""
    if not topic_id or butler.is_butler_topic(topic_id, chat_id) or not access.agent_chat(chat_id):
        return False
    try:
        return not load_topic(Path(state_dir), topic_id).get("proxy")
    except (OSError, ValueError):
        return False


def offered(access, state_dir, job, topic_id="") -> bool:
    """Whether ``job``'s turn message carries ``RULE``: on (``enabled``), the owner's own turn, a topic that may hand on
    (``topic_id``, else the job's)."""
    topic_id = str(topic_id or job_field(job, "topic_id") or "")
    return enabled() and direct(job, access) and topic_ok(state_dir, topic_id, str(job_field(job, "chat_id") or ""), access)


def _parse_targets(raw) -> list[str]:
    if isinstance(raw, str):
        raw = [part.strip() for part in re.split(r"[\s,，、;；]+", raw) if part.strip()]
    if not isinstance(raw, (list, tuple)):
        return []
    out, seen = [], set()
    for item in raw:
        token = str(item or "").strip()
        if not token or token in seen:
            continue
        if TARGET_TOKEN_RE.fullmatch(token) or HEX_TOPIC_RE.fullmatch(token):
            seen.add(token)
            out.append(token)
            if len(out) >= TARGETS_MAX:
                break
    return out


def _wanted_item(raw) -> dict | None:
    if isinstance(raw, str):
        raw = {"ask": raw}
    if not isinstance(raw, dict):
        return None
    ask = " ".join(str(raw.get("ask") or "").split())
    if not ask:
        return None
    targets = _parse_targets(raw.get("targets") if raw.get("targets") is not None else raw.get("target"))
    work_id = str(raw.get("work_id") or raw.get("item_id") or "").strip()[:128]
    return {
        "ask": cut(ask, ASK_CHARS),
        "why": cut(" ".join(str(raw.get("why") or "").split()), WHY_CHARS),
        **({"back": True} if raw.get("back") is True else {}),
        **({"targets": targets} if targets else {}),
        **({"work_id": work_id} if work_id else {}),
    }


def wanted(cp) -> dict | None:
    """The checkpoint's ``ask_butler`` as {ask, why} (a text alone is the ask), cut to what is shown, with ``back`` (交回:
    BACK_RULE) when it says true; None without one."""
    raw = cp.get(FIELD) if isinstance(cp, dict) else None
    item = _wanted_item(raw)
    if item is None:
        return None
    item.pop("targets", None)
    return item


def wanted_lead(cp) -> dict | None:
    """The checkpoint's ``ask_lead`` (same-project lead coordination request), normalized; None without one."""
    raw = cp.get(LEAD_FIELD) if isinstance(cp, dict) else None
    return _wanted_item(raw)


def record_path(state_dir, key) -> Path:
    return Path(state_dir) / FOLDER / (hashlib.sha256(str(key).encode()).hexdigest()[:32] + ".json")


def lead_receipt_id(key) -> str:
    return project_lead.lead_receipt_id(key)


def lead_routed_to(state_dir, key, project_id) -> bool:
    """Whether ``key`` was already routed as a same-project ``lead_request`` into ``project_id`` (checked against both
    the handover ledger and the project's inbox file for crash/restart idempotency)."""
    if not state_dir or not key or not project_id:
        return False
    state = Path(state_dir)
    if project_lead.has_lead_request(state, project_id, key):
        return True
    saved = read_object(record_path(state, key))
    return (saved.get("route") == "lead" and str(saved.get("project_id") or "") == str(project_id)
            and saved.get("state") in ("routed_lead", "lead_paused"))


def same_words(text) -> str:
    return "".join(str(text or "").split())


LEAD_HANDED = ("routed_lead", "lead_paused", "lead_uncertain")
HANDED = ("sending", "sent", "uncertain", "not_queued", *LEAD_HANDED)  # Reached lead/butler, or may have: not handed again.


def handed_before(state_dir, topic_id, ask, now) -> bool:
    """Whether ``topic_id`` handed the same words on in the last SAME_DAYS days (a later turn that copied its checkpoint);
    words that certainly did not reach the butler (no butler, a send that failed) may go with a later turn."""
    try:
        paths = list((Path(state_dir) / FOLDER).glob("*.json"))
    except OSError:
        return False
    words = same_words(ask)
    for path in paths:
        record = read_object(path)
        if (record.get("topic_id") == topic_id and same_words(record.get("ask")) == words and record.get("state") in HANDED
                and now - float(record.get("at") or 0) < SAME_DAYS * 86400):
            return True
    return False


HISTORY_LOOK = 400  # Lines of the topic's history read back, newest first, for the owner's message.


def owner_words(state_dir, topic_id, message_id, key) -> str:
    """The owner's words the turn began with, as the Bridge took them in: the user line of ``message_id`` in the topic's
    history (core/attachments.py message_words: without the blocks the Bridge added), else the turn's record
    (app/butler_handoff.py asked)."""
    from contextlib import closing
    path = topic_file(Path(state_dir), topic_id).parent / "history.jsonl"
    try:
        with closing(history_lines(path, newest_first=True)) as lines:
            for number, line in enumerate(lines):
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


def message_text(label, ask, words) -> str:
    """The message the butler's turn reads, as the owner sees it at the top level: the owner's words first (what the butler
    goes by), then the topic's reading of them (a note)."""
    said = cut(" ".join(str(words or "").split()), WORDS_CHARS)
    return "\n".join((HEAD.format(label=label), *((f"你在 {label} 说：{said}",) if said else ()), f"{label} 的理解：{ask}"))


def butler_prompt(text, label, whole="", items=(), background="", back=False) -> str:
    """What the butler's model reads of the handed-on message ``text``: the message itself, then, for an ask with ``back``
    and 协作 on, that the result goes back to the topic by itself (``BACK_NOTE``); the card and the history show ``text``
    alone."""
    out = text
    if back and turn_source.enabled():
        out += "\n\n" + BACK_NOTE.format(label=label)
    return out


def _numbered_topic(state: Path, chat: str, number: int) -> str:
    """Read-only lookup of T<number> in ``chat`` via topic files without importing butler_topics."""
    for path in topic_files(state):
        data = read_object(path)
        if data.get("topic_number") == number and (not chat or str(data.get("chat_id") or "") == chat):
            tid = str(data.get("topic_id") or path.parent.name)
            if tid:
                return tid
    return ""


def _resolve_target_token(state: Path, chat: str, token: str) -> str:
    match = TARGET_TOKEN_RE.fullmatch(token)
    if match:
        return _numbered_topic(state, chat, int(match.group(1)))
    if HEX_TOPIC_RE.fullmatch(token):
        return token if topic_file(state, token).is_file() else ""
    return ""


def resolve_targets(state_dir, chat_id, source_topic, project_record, ask_item) -> dict:
    """Resolve target topic references from explicit ``targets`` and prose ``T<num>`` tokens against disk state.
    Returns {same_project: [(label, tid)], cross_project: [(label, tid, pid)], external: [(label, tid)], unknown: [raw]}."""
    state = Path(state_dir)
    chat = str(chat_id or "")
    pid = str(project_record.get("id") or "") if isinstance(project_record, dict) else ""
    members = set(t for t in (project_record.get("threads") or ()) if isinstance(t, str)) if isinstance(project_record, dict) else set()
    same, cross, external, unknown = [], [], [], []
    seen_tids = {str(source_topic or "")}

    explicit = list(ask_item.get("targets") or ())
    prose_text = f"{ask_item.get('ask') or ''} {ask_item.get('why') or ''}"
    prose_tokens = [f"T{m.group(1)}" for m in PROSE_TOPIC_RE.finditer(prose_text)]

    def classify(token: str, is_explicit: bool) -> None:
        tid = _resolve_target_token(state, chat, token)
        if not tid:
            if is_explicit:
                unknown.append(token)
            return
        if tid in seen_tids:
            return
        seen_tids.add(tid)
        tdata = load_topic(state, tid)
        if not tdata or (chat and tdata.get("chat_id") and tdata.get("chat_id") != chat):
            if is_explicit:
                unknown.append(token)
            return
        lbl = topic_label(state, tid) or token
        if butler.is_butler_topic(tid, chat) or tdata.get("proxy"):
            external.append((lbl, tid))
            return
        tproj = projects.topic_project(state, tid)
        if tproj is not None and tproj.role == projects.MEMBER:
            if pid and tproj.id == pid and tid in members:
                same.append((lbl, tid))
            else:
                cross.append((lbl, tid, tproj.id))
            return
        external.append((lbl, tid))

    for token in explicit:
        classify(token, True)
    for token in prose_tokens:
        classify(token, False)
    return {"same_project": same, "cross_project": cross, "external": external, "unknown": unknown}


def is_butler_only(state_dir, chat_id, ask_item, project_record) -> bool:
    """Whether the request explicitly asks for a butler-only operation (new project, membership change, steward,
    ordinary topic creation, or another open project by name)."""
    text = f"{ask_item.get('ask') or ''} {ask_item.get('why') or ''}"
    if BUTLER_ONLY_RE.search(text):
        return True
    cur_pid = str((project_record or {}).get("id") or "")
    cur_name = str((project_record or {}).get("name") or "").strip()
    scrubbed = text.replace(cur_name, "") if cur_name else text
    for rec in projects.records(Path(state_dir), chat_id=str(chat_id or "") or None):
        other_pid = str(rec.get("id") or "")
        if not other_pid or other_pid == cur_pid or rec.get("expired"):
            continue
        other_name = str(rec.get("name") or "").strip()
        if not other_name or other_name == cur_name:
            continue
        if f"「{other_name}」" in scrubbed or (len(other_name) >= 3 and other_name in scrubbed):
            return True
    return False


def _same_project_hint(ask_item, project_record) -> bool:
    """Whether an ``ask_butler`` text explicitly points at this project's own lead or internal coordination."""
    text = f"{ask_item.get('ask') or ''} {ask_item.get('why') or ''}"
    if SAME_LEAD_HINT_RE.search(text):
        return True
    name = str((project_record or {}).get("name") or "").strip()
    if len(name) >= 2 and name in text and ("负责人" in text or "专项内" in text):
        return True
    return False


def membership_changed(record, topic_id, current_proj) -> bool:
    """Whether ``topic_id``'s project membership changed while ``record`` was running (moved out or moved into a
    different project since the turn started)."""
    expected_pid = str(record.get("ask_project_id") or "")
    if expected_pid:
        return current_proj is None or str(current_proj.get("id") or "") != expected_pid
    if current_proj is None:
        return False
    job_at = epoch_seconds(record.get("created_at"))
    if not job_at:
        return False
    joined = projects.joined_at(current_proj, topic_id)
    if joined and joined > job_at + 1.0:
        return True
    for row in reversed(current_proj.get("joins") or ()):
        if isinstance(row, dict) and row.get("topic") == topic_id and not row.get("left_at"):
            at = row.get("at")
            if isinstance(at, (int, float)) and float(at) > job_at + 1.0:
                return True
            break
    return False


def decide_route(state_dir, chat_id, topic_id, record, lead_ask, butler_ask) -> tuple:
    """System-verified routing decision for a member or ordinary topic turn.
    Returns one of:
      - ("lead", project_record, item, resolved_targets)
      - ("butler", item)
      - ("reject", outcome_code, detail_dict)
    """
    state = Path(state_dir)
    proj = member_project(state, topic_id, chat_id)
    changed = membership_changed(record, topic_id, proj)

    if lead_ask is not None:
        if proj is None or changed:
            return ("reject", "membership_changed", {})
        resolved = resolve_targets(state, chat_id, topic_id, proj, lead_ask)
        butler_only = is_butler_only(state, chat_id, lead_ask, proj)
        has_external = bool(resolved["cross_project"] or resolved["external"] or resolved["unknown"])
        if has_external or butler_only:
            # Explicit cross-project / external / butler-only ask mistakenly placed in ask_lead: preserve butler route.
            return ("butler", butler_ask or lead_ask)
        if proj.get("expired") or projects.state_of(proj) == projects.CANCELLED:
            return ("reject", "lead_unavailable", {"project": str(proj.get("name") or "")})
        return ("lead", proj, lead_ask, resolved)

    # Checkpoint only has ask_butler.
    assert butler_ask is not None
    if proj is None or changed or proj.get("expired") or projects.state_of(proj) == projects.CANCELLED:
        return ("butler", butler_ask)
    if is_butler_only(state, chat_id, butler_ask, proj):
        return ("butler", butler_ask)
    resolved = resolve_targets(state, chat_id, topic_id, proj, butler_ask)
    if resolved["cross_project"] or resolved["external"] or resolved["unknown"]:
        return ("butler", butler_ask)
    if resolved["same_project"] or _same_project_hint(butler_ask, proj):
        return ("lead", proj, butler_ask, resolved)
    return ("butler", butler_ask)


def lead_receipt_text(label, record, cp, ask_item, words, resolved) -> str:
    """Format the ``lead_request`` inbox receipt with explicit provenance, evidence and non-impersonation boundary."""
    job_id = record.get("job_id")
    said_id = str(record.get("message_id") or "")
    status = str(record.get("status") or "")
    targets = [lbl for lbl, _ in resolved.get("same_project") or ()]
    parts = [f"同专项协调请求（来自 {label} 任务 #{job_id}，非主人直接向负责人发令，由你决定是否派活）"]
    ev = []
    if said_id:
        ev.append(f"依据 msg:{said_id}")
    if words:
        ev.append(f"主人在 {label} 原话：「{cut(' '.join(str(words).split()), 100)}」")
    if ev:
        parts.append("；".join(ev))
    if targets:
        parts.append(f"涉及同专项目标：{'、'.join(targets)}")
    parts.append(f"请求：{cut(ask_item['ask'], ASK_CHARS)}")
    if ask_item.get("why"):
        parts.append(f"原因：{cut(ask_item['why'], WHY_CHARS)}")
    if status == "done":
        summary = turn_summary(record, cp, min(SUMMARY_CHARS, 100))
        if summary:
            parts.append(f"{label} 本轮结果：{cut(summary, 90)}")
    elif status == "waiting_user":
        parts.append(f"{label} 本轮状态：等待主人回答")
    if ask_item.get("back") and turn_source.enabled():
        parts.append(f"要求做完交回 {label}（你照常派活，Bridge 会自动把结论交回）")
    return "。".join(parts)


def _reopen_if_idle_or_done(state: Path, project_id: str) -> dict:
    """Reopen only an IDLE-folded or DONE project on an owner-triggered direct same-project request;
    never bypass OWNER_STOP or GUARD_REASONS (tokens/wakes/stalled) pauses."""
    now = time.time()

    def change(data):
        st = projects.state_of(data)
        if st == projects.DONE:
            rows = data.get("reopened")
            rows = data["reopened"] = rows if isinstance(rows, list) else []
            rows.append({"at": now, "job": str(data.get("state_job") or ""),
                         "summary": cut(str(data.get("state_reason") or ""), 200)})
            del rows[:-10]
            for name in ("state_job", "conclusion_message_id"):
                data.pop(name, None)
            data["state"], data["state_reason"] = projects.ACTIVE, ""
            card = data.get("card")
            if isinstance(card, dict) and card.get("closed"):
                card["closed"], card["digest"] = False, ""
                card.pop("settled_at", None)
            data.pop("stall", None)
            wakes = data.get("wakes") if isinstance(data.get("wakes"), dict) else {}
            data["wakes"] = {**wakes, "streak": 0, "recent": []}
        elif st == projects.PAUSED and data.get("state_reason") == projects.IDLE:
            data.pop("idle", None)
            data["idle_reopened_at"] = now
            data["state"], data["state_reason"] = projects.ACTIVE, ""
            data.pop("stall", None)
            wakes = data.get("wakes") if isinstance(data.get("wakes"), dict) else {}
            data["wakes"] = {**wakes, "streak": 0, "recent": []}

    return projects.update(state, project_id, change)


def collect(gateway, job, ctx) -> None:
    """After a task's runner exited: its ``ask_lead`` / ``ask_butler`` routed with verified membership, as the module
    says. Never raises. Nothing in a task runner (app/detached.py after_job calls none there)."""
    if getattr(gateway.runtime, "in_runner", False):
        return
    try:
        if not enabled():
            return
        record = find_job_record(ctx.state_dir, str(getattr(job, "message_id", "") or ""))
        path = str((record or {}).get("checkpoint_path") or "")
        cp = read_checkpoint(Path(path)) if path else {}
        lead_ask = wanted_lead(cp)
        butler_ask = wanted(cp)
        if not lead_ask and not butler_ask:
            return
        hand_on(gateway, job, ctx, record, butler_ask, lead_ask=lead_ask, cp=cp)
    except Exception as exc:  # noqa: BLE001 - the turn's ending goes on; the checkpoint keeps the ask
        gateway.runtime.log(f"butler ask collect failed job=#{getattr(job, 'job_id', '?')}: {type(exc).__name__}: {str(exc)[:200]}")


def _topic_ctx(state: Path, topic_id: str):
    """Minimal context for ``topic_lock`` matching ``project_clicks.topic_ctx`` without importing app.project_clicks."""
    return SimpleNamespace(history_path=topic_file(state, topic_id).parent / "history.jsonl")


def _late_lead_text(rtext: str, claimer: str) -> str:
    """Append an explicit dedup warning when ``thread_end`` of the same source job was already claimed before this
    ``lead_request`` arrived, so the lead reads the new request once without re-dispatching already-handled work."""
    note = (f"注意：该来源结束回执已被前序负责人轮次（{claimer}）读取；本条为迟到的新增协调请求，"
            "请先核对目标话题进展，已办事项勿重复派活")
    return f"{rtext}。{note}" if rtext else note


def _late_context_payload(rid: str, label: str, job_id: int, said_id: str, chosen: dict, words: str, target_ids: list[str]) -> dict:
    return {
        "receipt_id": rid,
        "source_job_id": job_id,
        "source_message_id": said_id,
        "ask": chosen.get("ask") or "",
        "why": chosen.get("why") or "",
        "targets": list(target_ids),
        "back": bool(chosen.get("back") and turn_source.enabled()),
        "owner_words": words,
        "at": time.time(),
    }


def _reconcile_lead_delivery(gateway, job, ctx, record, path, existing, lead_ask, ask, words, label) -> None:
    """Crash/restart recovery when ``butler-asks`` stopped at ``route='lead', state='sending'`` with an existing inbox file:
    re-verify source/target membership and repair ``thread_end`` merge / late-arrival metadata BEFORE marking ``routed_lead``."""
    state = Path(ctx.state_dir)
    topic = str(record.get("topic_id") or existing.get("topic_id") or "")
    chat = str(record.get("chat_id") or existing.get("chat_id") or "")
    key = str(record.get("key") or existing.get("job_key") or "")
    pid = str(existing.get("project_id") or "")
    rid = str(existing.get("receipt_id") or lead_receipt_id(key))
    job_id = int(record.get("job_id") or existing.get("job_id") or 0)
    said_id = str(record.get("message_id") or "")
    chosen = lead_ask or ask or {"ask": str(existing.get("ask") or ""), "why": str(existing.get("why") or ""),
                                 **({"back": True} if existing.get("back") else {}),
                                 **({"targets": list(existing.get("targets") or ())} if existing.get("targets") else {})}
    if not pid or not topic:
        return
    moved_out = False
    late_claimer = ""
    cur_proj = None
    with topic_lock(_topic_ctx(state, topic)), projects.lock_records(state, pid):
        cur_proj = member_project(state, topic, chat)
        if cur_proj is None or str(cur_proj.get("id") or "") != pid or membership_changed(record, topic, cur_proj):
            project_lead.void_stale_lead_request(state, pid, rid, "stale_moved")
            moved_out = True
        else:
            fresh_resolved = resolve_targets(state, chat, topic, cur_proj, chosen)
            if fresh_resolved["cross_project"] or fresh_resolved["external"] or fresh_resolved["unknown"]:
                project_lead.void_stale_lead_request(state, pid, rid, "stale_moved")
                moved_out = True
            else:
                target_ids = [tid for _, tid in fresh_resolved.get("same_project") or ()]
                claimed = project_lead.find_claimed_thread_end(state, pid, key)
                if claimed is not None:
                    late_claimer = str(claimed.get("taken_by") or "")
                    base_text = str(existing.get("text") or "")
                    project_lead.mark_lead_request_late(
                        state, pid, rid, late_claimer, text=_late_lead_text(base_text, late_claimer),
                    )
                    project_lead.attach_late_lead_context(
                        state, pid, str(claimed.get("id") or ""),
                        _late_context_payload(rid, label, job_id, said_id, chosen, words, target_ids),
                    )
                project_lead.supersede_thread_ends(state, pid, key, rid)
    if moved_out:
        return settle(gateway, job, ctx, record, path, existing, "membership_changed", label)
    extra = {"late_after_claimed_by": late_claimer} if late_claimer else {}
    write_json(path, {**existing, **extra, "state": "routed_lead", "recovered_at": time.time()},
               ensure_ascii=False, indent=2)
    if cur_proj and projects.state_of(cur_proj) == projects.ACTIVE:
        loop = getattr(gateway, "project_loop", None)
        if loop is not None and hasattr(loop, "nudge"):
            loop.nudge(pid)


def hand_on(gateway, job, ctx, record, ask, *, lead_ask=None, cp=None) -> None:
    state, access = Path(ctx.state_dir), gateway.runtime.access
    topic, chat, key = str(record.get("topic_id") or ""), str(record.get("chat_id") or ""), str(record.get("key") or "")
    reason = ("not-finished" if record.get("status") not in ENDED_WELL
              else "not-authorized" if not record.get("verified_reply_authorized")
              else "retry" if retried(record) or retried(job)
              else "not-the-owners" if not direct(record, access)
              else "topic" if not topic_ok(state, topic, chat, access) else "")
    if reason or not key:
        gateway.runtime.log(f"butler ask ignored reason={reason or 'no-key'} job=#{record.get('job_id')}")
        if reason == "retry" and topic_ok(state, topic, chat, access):
            tell(gateway, job, ctx, record, "retry", topic_label(state, topic) or topic[:8])
        return
    path, now = record_path(state, key), time.time()
    label = topic_label(state, topic) or topic[:8]
    said_id = str(record.get("message_id") or "")
    words = owner_words(state, topic, said_id, key)
    cp = cp if isinstance(cp, dict) else {}

    route_kind, route_payload = "", ()
    mine = {}
    with resource_lock("butler-ask", str(path)):  # The Bridge's own lock: collect runs in the Bridge alone.
        existing = read_object(path)
        if existing:
            # Crash/restart recovery for an interrupted local lead-inbox write (never replay Feishu sends, rule 1).
            if existing.get("route") == "lead" and existing.get("state") == "sending":
                existing_pid = str(existing.get("project_id") or "")
                existing_rid = str(existing.get("receipt_id") or lead_receipt_id(key))
                if existing_pid and (project_lead.inbox_dir(state, existing_pid) / f"{existing_rid}.json").is_file():
                    route_kind = "recover_lead"
                    route_payload = (existing,)
                # Inbox file never landed before crash: re-verify current membership below and attempt once.
            else:
                return  # Handed on (or tried) once already: a turn read twice hands on once.

        if route_kind != "recover_lead":
            decision = decide_route(state, chat, topic, record, lead_ask, ask)
            route_kind = decision[0]
            if route_kind == "reject":
                _, outcome, detail = decision
                chosen = lead_ask or ask or {"ask": "", "why": ""}
                mine = {"job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat,
                        "route": "lead", "ask": chosen["ask"], "why": chosen["why"], "state": outcome, "at": now}
                write_json(path, mine, ensure_ascii=False, indent=2)
                route_payload = (outcome, detail)
            elif route_kind == "lead":
                _, proj, chosen, resolved = decision
                if not existing and handed_before(state, topic, chosen["ask"], now):
                    gateway.runtime.log(f"lead ask skipped job=#{record.get('job_id')}: the same words were handed on")
                    return
                pid = str(proj["id"])
                rid = lead_receipt_id(key)
                rtext = lead_receipt_text(label, record, cp, chosen, words, resolved)
                target_ids = [tid for _, tid in resolved.get("same_project") or ()]
                mine = {
                    "job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat,
                    "route": "lead", "project_id": pid, "receipt_id": rid,
                    "ask": chosen["ask"], "why": chosen["why"],
                    **({"targets": target_ids} if target_ids else {}),
                    **({"back": True} if chosen.get("back") else {}),
                    "text": rtext, "state": "sending", "at": now,
                }
                write_json(path, mine, ensure_ascii=False, indent=2)
                route_payload = (proj, chosen, resolved, rid, rtext, target_ids)
            else:
                _, chosen = decision
                if not enabled():
                    return
                if handed_before(state, topic, chosen["ask"], now):
                    gateway.runtime.log(f"butler ask skipped job=#{record.get('job_id')}: the same words were handed on")
                    return
                text = message_text(label, chosen["ask"], words)
                prompt = butler_prompt(text, label, back=bool(chosen.get("back")))
                group = chat in getattr(getattr(access, "spaces", None), "personal_groups", ())
                mine = {"job_key": key, "job_id": record.get("job_id"), "topic_id": topic, "chat_id": chat,
                        "route": "butler", "ask": chosen["ask"], "why": chosen["why"],
                        **({"back": True} if chosen.get("back") else {}), "text": text,
                        "group": group, "state": "sending", "at": now}
                write_json(path, mine, ensure_ascii=False, indent=2)
                route_payload = (chosen, text, prompt, group)

    if route_kind == "recover_lead":
        (existing_rec,) = route_payload
        _reconcile_lead_delivery(gateway, job, ctx, record, path, existing_rec, lead_ask, ask, words, label)
        return

    if route_kind == "reject":
        outcome, detail = route_payload
        gateway.runtime.log(f"lead ask rejected job=#{record.get('job_id')}: {outcome}")
        tell(gateway, job, ctx, record, outcome, label, **detail)
        return

    if route_kind == "lead":
        proj, chosen, resolved, rid, rtext, target_ids = route_payload
        _deliver_to_lead(gateway, job, ctx, record, path, mine, proj, chosen, rid, rtext, target_ids, words, label)
        return

    chosen, text, prompt, group = route_payload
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
            from covey.app import lane_routing
            from covey.core import placement
            suppress_dm = lane_routing.should_suppress_dm(state, record, topic_id=topic) or placement.feishu_quiet(state)
            if suppress_dm:
                stage = "not_queued"
                message = f"{WEB_PREFIX}handover-{path.stem[:24]}"
                mine = {**mine, "message_id": message, "sent_at": time.time(), "dm_suppressed": True}
                write_json(path, {**mine, "state": "sent"}, ensure_ascii=False, indent=2)
                queued = queue_turn(gateway, base, app, chat, message, text, owner, topic,
                                    str(record.get("message_id") or ""), prompt=prompt)
                outcome = "" if queued is not None else "not_queued"
            else:
                stage = "uncertain"
                message = gateway.messenger.send_text(base.profile, chat, text,
                                                      gateway.voice.safe_key(f"butler-ask-{path.stem[:24]}"))
                if not message:
                    failure = last_failure()
                    outcome = "failed" if failure is not None and not failure.ambiguous else "uncertain"
                else:
                    stage, mine = "not_queued", {**mine, "message_id": message, "sent_at": time.time()}
                    write_json(path, {**mine, "state": "sent"}, ensure_ascii=False, indent=2)
                    queued = queue_turn(gateway, base, app, chat, message, text, owner, topic,
                                        str(record.get("message_id") or ""), prompt=prompt)
                    outcome = "" if queued is not None else "not_queued"
    except Exception as exc:  # noqa: BLE001 - said in the topic as what became of it
        gateway.runtime.log(f"butler ask raised job=#{record.get('job_id')} as {stage}: "
                            f"{type(exc).__name__}: {str(exc)[:200]}")
        outcome = stage
    if outcome:
        return settle(gateway, job, ctx, record, path, mine, outcome, label)
    write_json(path, {**mine, "state": "sent", "butler_job": queued}, ensure_ascii=False, indent=2)
    gateway.runtime.log(f"butler ask handed on job=#{record.get('job_id')} topic={topic[-8:]} "
                        f"message={mine['message_id'][-8:]}")


def _deliver_to_lead(gateway, job, ctx, record, path, mine, proj, chosen, rid, rtext, target_ids, words, label) -> None:
    """Deliver a verified same-project coordination request silently into the project lead's inbox and nudge wake-up.
    Serialized with ``project_members.move_topic``/``leave_topic`` and ``project_loop.end_receipt`` via
    ``topic_lock -> projects.lock_records`` so a concurrent membership change never leaks a request to the old lead,
    and an already-claimed ``thread_end`` never triggers duplicate processing while preserving the late request context."""
    from covey.app.relay_send import relay_path

    state = Path(ctx.state_dir)
    pid = str(proj["id"])
    topic = str(record.get("topic_id") or "")
    chat = str(record.get("chat_id") or "")
    key = str(record.get("key") or "")
    status = str(record.get("status") or "")
    said_id = str(record.get("message_id") or "")
    job_id = int(record.get("job_id") or 0)

    rejected = ""
    fresh_proj = None
    late_claimer = ""
    write_failed = None
    with topic_lock(_topic_ctx(state, topic)), projects.lock_records(state, pid):
        cur_proj = member_project(state, topic, chat)
        if cur_proj is None or str(cur_proj.get("id") or "") != pid or membership_changed(record, topic, cur_proj):
            rejected = "membership_changed"
        else:
            fresh_resolved = resolve_targets(state, chat, topic, cur_proj, chosen)
            if fresh_resolved["cross_project"] or fresh_resolved["external"] or fresh_resolved["unknown"]:
                rejected = "membership_changed"
            else:
                target_ids = [tid for _, tid in fresh_resolved.get("same_project") or ()]
                try:
                    fresh_proj = _reopen_if_idle_or_done(state, pid)
                except (KeyError, ValueError, OSError):
                    fresh_proj = projects.read_record(state, pid) or cur_proj
                if not fresh_proj or fresh_proj.get("expired") or projects.state_of(fresh_proj) == projects.CANCELLED:
                    rejected = "lead_unavailable"
                else:
                    try:
                        relayed = read_object(relay_path(state, key)).get("state") == "sent"
                        claimed = project_lead.find_claimed_thread_end(state, pid, key)
                        if claimed is not None:
                            late_claimer = str(claimed.get("taken_by") or "")
                            # Reading ``thread_end`` did not show this late ``lead_request`` to the lead:
                            # leave it unread (no ``taken_by``) with an explicit late-arrival dedup note so the lead
                            # actually reads the new content once (quiet re-wake allowed) without re-dispatching.
                            project_lead.add_receipt(
                                state, pid, project_lead.LEAD_REQUEST_KIND, _late_lead_text(rtext, late_claimer),
                                thread=topic, receipt_id=rid,
                                late_after_claimed_by=late_claimer,
                                outcome=status, relayed=relayed, source_job_key=key, source_job_id=job_id,
                                source_message_id=said_id, targets=target_ids,
                                back=bool(chosen.get("back") and turn_source.enabled()),
                                ask=chosen["ask"], owner_words=words,
                                work_id=str(chosen.get("work_id") or ""),
                            )
                            project_lead.attach_late_lead_context(
                                state, pid, str(claimed.get("id") or ""),
                                _late_context_payload(rid, label, job_id, said_id, chosen, words, target_ids),
                            )
                        else:
                            project_lead.add_receipt(
                                state, pid, project_lead.LEAD_REQUEST_KIND, rtext, thread=topic, receipt_id=rid,
                                outcome=status, relayed=relayed, source_job_key=key, source_job_id=job_id,
                                source_message_id=said_id, targets=target_ids,
                                back=bool(chosen.get("back") and turn_source.enabled()),
                                ask=chosen["ask"], owner_words=words,
                                work_id=str(chosen.get("work_id") or ""),
                            )
                        project_lead.supersede_thread_ends(state, pid, key, rid)
                    except Exception as exc:  # noqa: BLE001 - uncertain local write must not double-deliver to butler
                        write_failed = exc

    if rejected == "membership_changed":
        return settle(gateway, job, ctx, record, path, mine, "membership_changed", label)
    if rejected == "lead_unavailable":
        return settle(gateway, job, ctx, record, path, mine, "lead_unavailable", label,
                      project=str((fresh_proj or proj).get("name") or ""))
    if write_failed is not None:
        gateway.runtime.log(f"lead ask write uncertain job=#{job_id} project={pid[:8]}: "
                            f"{type(write_failed).__name__}: {str(write_failed)[:160]}")
        return settle(gateway, job, ctx, record, path, mine, "lead_uncertain", label)

    extra = {"late_after_claimed_by": late_claimer} if late_claimer else {}
    st = projects.state_of(fresh_proj)
    if st == projects.PAUSED:
        why = projects.reason_words(fresh_proj) or str(fresh_proj.get("state_reason") or "已暂停")
        write_json(path, {**mine, **extra, "state": "lead_paused", "routed_at": time.time()}, ensure_ascii=False, indent=2)
        gateway.runtime.log(f"lead ask stored in paused project job=#{job_id} project={pid[:8]} reason={why}")
        tell(gateway, job, ctx, record, "lead_paused", label,
             project=cut(str(fresh_proj.get("name") or "当前专项"), 30), why=why)
        return

    write_json(path, {**mine, **extra, "state": "routed_lead", "routed_at": time.time()}, ensure_ascii=False, indent=2)
    gateway.runtime.log(f"lead ask routed job=#{job_id} topic={topic[-8:]} project={pid[:8]} receipt={rid}"
                        + (f" late_after={late_claimer}" if late_claimer else ""))
    loop = getattr(gateway, "project_loop", None)
    if loop is not None and hasattr(loop, "nudge"):
        loop.nudge(pid)


def queue_turn(gateway, base, app, chat, message, text, owner, topic, said, *, prompt="") -> str | None:
    """The butler's turn on ``message`` (the bot's message at the top level), queued behind whatever of the butler's runs:
    its topic.json as the settings say (app/butler.py keep_topic), the message the butler's, its history line, and the job
    with the turn source ``handover``. The job's message id, None when it was not queued."""
    app = gateway.topics.apps.get(gateway.butler.keep_topic(base, app, chat)) or app
    topic_id = butler.butler_topic_id(chat)
    remember_topic_message(base.state_dir, topic_id, chat, message)
    target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    if target.topic_id != topic_id:
        return None
    source = turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER,
                              origin={"topic": topic, "message_id": said, "chat": chat})
    append_history(target.history_path, "user", text,
                   {"message_id": message, "chat_id": chat, **({"sender_id": owner} if owner else {})})
    job = app.submission.enqueue_chat_job(target, text, chat, message, prompt_content=prompt or text, sender_id=owner,
                                          source=source)
    return None if job is None else str(getattr(job, "message_id", "") or message)


def settle(gateway, job, ctx, record, path, mine, outcome, label, **extra) -> None:
    """Not handed on: the record says why, and a line in the topic's thread tells the owner."""
    write_json(path, {**mine, "state": outcome}, ensure_ascii=False, indent=2)
    gateway.runtime.log(f"butler ask not handed on job=#{record.get('job_id')}: {outcome}")
    tell(gateway, job, ctx, record, outcome, label, **extra)


def tell(gateway, job, ctx, record, outcome, label, **extra) -> None:
    jctx = context_for_job(ctx, job)
    gateway.messenger.send_message(jctx.profile, str(record.get("chat_id") or ""),
                                   NOT_HANDED[outcome].format(label=label, **extra),
                                   gateway.voice.key("butler-ask-" + outcome, record.get("key") or ""), voice=gateway.voice,
                                   reply_to_message_id=jctx.reply_to_message_id)


def back_of(state_dir, butler_job_key) -> dict:
    """交回 (T1142): the topic a butler turn hands results back to, when ``butler_job_key`` is its turn on a topic's ask
    (turn source ``handover``) and that ask said ``back``: {topic, chat, message_id (the owner's message the topic's turn
    began with), job_key, job_id, words (his words), ask}; {} otherwise. Read from the records alone: the butler's job, the
    topic's job its origin names, and the ask's record (``record_path`` of that job's key)."""
    state = Path(state_dir)
    job = find_job_record(state, str(butler_job_key or "")) or {}
    if turn_source.kind(job) != turn_source.HANDOVER:
        return {}
    origin = turn_source.origin(job)
    topic, said = origin.get("topic", ""), origin.get("message_id", "")
    asker = find_job_record(state, said) if topic and said else None
    if not asker or str(asker.get("topic_id") or "") != topic:
        return {}
    key = str(asker.get("key") or "")
    mine = read_object(record_path(state, key)) if key else {}
    if not mine.get("back") or mine.get("topic_id") != topic:
        return {}
    return {"topic": topic, "chat": str(job.get("chat_id") or mine.get("chat_id") or ""), "message_id": said,
            "job_key": key, "job_id": int(asker.get("job_id") or 0), "ask": str(mine.get("ask") or ""),
            "words": owner_words(state, topic, said, key)}


def answered(gateway, job, ctx) -> None:
    """After the butler's turn on a topic's ask (turn source ``handover``) ended done with its reply authorized: that reply,
    cut, as one line in the asking topic's thread (``ANSWERED_LINE``), so what became of it is seen where it was asked; the
    reply goes as the butler's turn saved it (rule 5), once a turn (the Bridge's own key). Never raises; nothing in a task
    runner or without a butler to hand to (``enabled``)."""
    if getattr(gateway.runtime, "in_runner", False) or not enabled():
        return
    try:
        record = find_job_record(Path(ctx.state_dir), str(getattr(job, "message_id", "") or "")) or {}
        if (turn_source.kind(record) != turn_source.HANDOVER or record.get("status") != "done"
                or not record.get("verified_reply_authorized")):
            return
        topic, chat = turn_source.origin(record).get("topic", ""), str(record.get("chat_id") or "")
        data = load_topic(Path(ctx.state_dir), topic) if topic else {}
        root = str(data.get("root_id") or "")
        if not root or data.get("chat_id") != chat:
            return  # A topic with no thread of its own (or another chat's): the top level says it already.
        text = saved_reply(gateway, record)
        if not text:
            return
        label = topic_label(Path(ctx.state_dir), topic) or topic[:8]
        line = ANSWERED_LINE.format(label=label, text=cut(" ".join(text.split()), ANSWERED_CHARS))
        jctx = context_for_job(ctx, job)
        gateway.messenger.send_message(jctx.profile, chat, line,
                                       gateway.voice.key("butler-answered", str(record.get("key") or "")),
                                       voice=gateway.voice, reply_to_message_id=root)
    except Exception as exc:  # noqa: BLE001 - the top level has the answer all the same
        gateway.runtime.log(f"butler ask answer not told job=#{getattr(job, 'job_id', '?')}: "
                            f"{type(exc).__name__}: {str(exc)[:160]}")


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
