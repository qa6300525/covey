"""The tools of a project's lead (docs/architecture.md 专项, core/butler_tool_specs.py PROJECT_TOOLS), handlers as
app/butler/butler_env.py describes them; app/butler/butler_tools.py puts them with the butler's. Only the job of a project's lead
(app/project/project_lead.py, COVEY_PROJECTS=1) may call them: ``lead`` finds the project from the job's topic and refuses any other.

- ``project_topic_start``, ``project_topic_send`` hand the work to the project's member topics through the butler's own
  functions (app/butler/butler_topics.py topic_start, topic_send: a call from a lead's job opens or feeds a member topic, ``lead_of``).
  A project has no limit on the member topics working at once (deploys that would clash queue instead). Work for a topic
  whose model's gateway quota is spent until its reset is not sent: the lead hears when it is back and to switch first
  (``spent_quota``, core/quota_hold.py). Nor is work for a topic whose latest task the owner stopped himself, unless he has
  let it go on since (``owner_held``, T990): the lead asks him first; the butler's hand-on of his words is not held.
- ``project_topic_stop`` stops one member topic for the owner (its tasks, and the question it waits on, which is cancelled
  with the reason ``lead_stop``, and the automatic retries it had waiting: ``stop_topic``); the topic stays in the project's
  list and counts as ended.
- ``project_ask`` (WAVE12 C4): what the owner is to decide, as a question card under every style. The questions are written
  into the lead turn's own checkpoint (core/jobs.py checkpoint_file, under its lock) with ``origin`` ``project_ask``: at the
  turn's end app/turns/runs.py makes the card of them as of any turn's checkpoint (the 等你 count, the web page, T889's node budget),
  the question record keeps the origin. A second call, or a later turn's, takes the lead's questions still pending in (their
  ids kept), at most ASK_MAX; the older card folds once the new one is shown (app/questions/questions.py fold_older_questions). A
  deploy question (``kind`` deploy with ``deploy``) the owner says yes to gives an approval (app/project/project_approvals.py).
- ``project_note`` (a line for the project's card; ``report`` marks what the owner is to hear, filtered by the style; the
  kind ``ask`` of W0-2 is taken one release more and asked with ``project_ask``),
  ``project_goal`` (the goal and its done-when as the lead keeps them, ``lead_goal``: the web page shows it under the project's name),
  ``project_remember`` (the project's memory: ``kind`` rule or note, a ``title`` of at most 40 characters, through the one
  write gate, core/memory_gate.py write, 负责人记的: it holds at once in the project and waits for no one, and the lead's card
  says "负责人记下了：…" with 不对 (the job's ``lead_notes``, app/memory/memory_collect.py show); the older kinds that wrote memory.json
  straight are gone (T908 M3b). A line that is a state of the moment, ``SNAPSHOT`` or the gate's, is refused: it goes to the
  brief or ``project_note``; a rule past the project's room for the lead's rules (core/memory_review.py RULE_CAPS) is refused
  until it merges or demotes one), ``project_memory_revise`` (the lead updates, replaces or puts away a line of it, by its id or
  short code, ``revise_refusal`` says whose lines it may not touch; a decision of decisions.jsonl through core/memstore.py;
  each change in the memory's 记录, core/memstore.py noted), ``project_style``, ``project_finish`` write the project's record
  (core/projects.py update, under its record lock; no Feishu call). ``project_finish`` refuses a project 整理专项 made that the
  owner has not spoken to (in the lead's topic, through the butler's project_send, on the project's own cards or page:
  ``owner_lead_at``) and whose lead has opened or fed no topic (``finish_gate``, W2-C).
- ``project_answer`` and ``project_escalate`` are phase 2's question triage (P2-5, COVEY_PROJECT_TRIAGE=1; they are listed
  to the lead only then, and answer that it is off otherwise): the lead answers a member topic's held choice question as the
  owner would (the question's own submit path, with a note that the lead answered) or hands it to the owner with a reason
  (app/project/triage.py). An answer stands on ``evidence`` the Bridge checks (app/project/triage.py grounds), with 协作 on or off (W0-2):
  no ground of the owner's that still holds, no answer.
- With 协作 on, ``project_checklist`` keeps the project's 目标检查表 (core/project_checklist.py), and ``project_finish``
  refuses while an item of it is not met or a 协作 gap is not dealt with (``checklist_gate``). An item turned ``dropped``
  names the owner's word for it, which the Bridge checks (``dropped_bases``: his message in the project, or a question
  he answered himself; W2-C). Also with it on, the 简报
  (docs/projects.md 项目简报): ``project_goal``'s ``background``, ``project_checklist``'s ``actions`` (core/project_actions.py),
  and the optional ``action`` and ``item`` of ``project_topic_start`` and ``project_topic_send``, which hang the topic on them
  (``place_of`` looks at the ids before anything is done, ``hang`` writes them once the topic is a member).

- ``project_downgrade`` (话题优先, COVEY_TOPIC_FIRST=1, listed only then): the lead found one line only, and the project of at most
  one topic becomes an ordinary topic as the owner's 不要专项 makes it one (app/project/project_clicks.py downgrade), the calling turn spared.

A tool that hands out, stops, answers or asks (``acted``) notes what the lead's turn did ({job, whats, at}): a wake-up turn's
report line names it under the styles that tell each step (app/project/project_loop.py report_out); the reply itself is the owner's
only when he was there (WAVE12 C4, C5).

``project_topic_start`` and ``project_topic_send`` take an ``approval``: the Bridge checks it (app/project/project_approvals.py check:
this project's, active, the commits the task names all of its batch), heads the handoff with its line and consumes it. Any
line of the lead's own words that starts with ``[Bridge`` is handed on as ``〔负责人写的〕[Bridge…`` (``unforged``): only the
Bridge's head note says what the owner approved.

A refusal is a ValueError, which app/butler/butler_tools.py ButlerTools.execute turns into an answer the lead reads."""
from __future__ import annotations

import secrets

import dataclasses
import json
import re
import time
from pathlib import Path

from covey.app.butler import butler_asks, butler_topics
from covey.app.project import lead_thread, project_approvals, project_end, project_lead, triage as triage_flow
from covey.app.butler.butler_handoff import choice_error
from covey.app.butler.butler_env import reply
from covey.core import (ask_kinds, butler, memory, memory_gate, memstore, project_actions, project_memory, projects, question_gate,
                        quota_hold, reply_check, triage)
from covey.core import topic_first
from covey.core import turn_source
from covey.core.channel_ids import is_owner_direct_message_id
from covey.core import project_checklist as checklist
from covey.core import project_proposals as proposals
from covey.core.checkpoint import read_checkpoint
from covey.core import limits
from covey.core.jobs import checkpoint_file, find_job_record, stopped_by_owner, topic_job_records, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_private_text
from covey.core.store import directory_store
from covey.core.text import cut, kept_lines, zi_count
from covey.core.topics import topic_label

KINDS = ("milestone", "thread", "note")  # project_note's. Its W0-2 ``ask`` is asked with project_ask one release more (``project_note``).
ASK_ORIGIN = "project_ask"  # A question record's and a checkpoint's ``origin``: the lead asked it with project_ask.
ASK_MAX = limits.ASK_MAX  # Questions on one card of the lead's (core/butler_tool_specs.py PROJECT_ASK maxItems).
OVERLONG_ROWS = limits.OVERLONG_ROWS  # The longest lines a refusal of an overlong note names (``overlong``).
FORGED = "〔负责人写的〕"  # Before a line of the lead's own words that starts with "[Bridge" (``unforged``).
APPROVAL = "_approval_line"  # The verified approval line project_topic_start/send hand app/butler/butler_topics.py (never the lead's).
NEW_KINDS = ("rule", "note")  # core/memstore.py's: a 规矩 and a 资料 of the project (``project_remember`` with a ``title``).
# The kinds project_memory_revise takes: the two new ones, then the older ones of the lines already there (style is
# project_style's; practice and pitfall are the older names of constraint). project_remember takes the new two alone.
MEMORY_KINDS = (*NEW_KINDS, *project_memory.KINDS[:-1], *project_memory.LEGACY_KINDS)
OFFERED_KINDS = NEW_KINDS
# A line that holds for a moment, not for the project: a release number or generation in production, the cluster's room now, how
# far something is, who does what now, by when (T852, T908 M3b). It goes stale at once and sits in every turn after, so it is
# the brief's or a ``project_note``, not a memory.
SNAPSHOT = re.compile(r"现网第\s*\d+\s*代|第\s*\d+\s*代(?:部署|发版|发布|版本)|余量\s*[约≈]?\s*\d+\s*卡|剩余\s*\d+\s*卡|"
                      r"(?:当前|目前|现在)(?:进度|已完成|完成)\s*\d+\s*[%/]|进度\s*\d+\s*%|"
                      r"(?<![A-Za-z0-9])T\d+\s*(?:负责|在做|在跑|接手|跟进)|"
                      r"(?:优先|固定|默认)?(?:复用|交给|走|派给)\s*T\d+|"
                      r"(?<!每)(?:\d{1,2}\s*月\s*\d{1,2}\s*日|\d{1,2}-\d{1,2}|周[一二三四五六日天]|月底|月初)\s*(?:前|之前|以前)?\s*"
                      r"(?:完成|上线|交付|做完|发布|提测)")
SNAPSHOT_REFUSED = ("这是会变的现状或按 T 号钉死的分工（发版号、线上版本、集群余量、进度、固定交给某个 T 号、几号前交付这类），过后就过时，不要记进专项记忆：")
BRIEF_PLACE = "写进项目简报（project_goal 的 background）或 project_note（专项卡上的进展）；记忆里只放长期成立的规矩和资料。"
NOTE_PLACE = "写 project_note（专项卡上的进展）；记忆里只放长期成立的规矩和资料。"
REMEMBER_KINDS = "kind 要是 rule 或 note（rule 规矩：以后照做的；note 资料：供参考的事实、联系人、做法）。"
REVISE_ACTIONS = ("update", "supersede", "retire")
ACTED_KEPT = 40  # The record's ``acted`` rows kept: one a lead turn that handed out, stopped or answered.
TRIAGE_OFF = "问题分流没有开：负责人不能替用户答题，也不能转交问题；话题里的问题会直接问用户。"
CHECKLIST_OFF = "协作没有开（COVEY_COLLAB）：没有目标检查表，收尾照原来的规则。"
BRIEF_OFF = "协作没有开（COVEY_COLLAB）：没有简报，不能带 background、action、item。"
FINISH_NEXT = ("现在不能收尾。先安排补齐：独立的补做或验收用 project_topic_start 开新话题，原话题交付有缺口再用 project_topic_send 返工；核对过证据再用 project_checklist "
               "把那一条标 done（写 evidence）；用户说不要了的标 dropped，gap 写用户怎么说的，evidence 写他的依据（msg:<消息 id> 或 "
               "ask:<问题 token>）；协作缺口处理完用 close_gaps 写怎么处理的。要用户定范围或取舍的，合成一个问题用 project_ask 问他。")
HANDED = ("start", "send", "fork")  # What of ``acted`` is the lead handing out work (``finish_gate``); a stop, an answer or a question is not.
SEND_DELIVERIES = ("queue", "steer")
REUSE_REASONS = ("rework", "fix", "same_change")


def lead(env, request) -> tuple:
    """(project id, its record) of the project whose lead's job made ``request``; ValueError when there is none: the
    switch is off, the job is not a lead's, or its record cannot be read."""
    if not projects.enabled():
        raise ValueError("专项没有开")
    state = Path(env.state_dir)
    job = find_job_record(state, request.job_key) or {}
    topic = str(job.get("topic_id") or "")
    if not topic or not butler.is_lead(topic, job.get("chat_id")):
        raise ValueError("只有专项的负责人能用这个工具")
    found = projects.topic_project(state, topic)
    record = projects.read_record(state, found.id) if found is not None else {}
    if not record:
        raise ValueError("读不到这个专项的记录")
    return found.id, record


STATE_NAMES = {projects.PAUSED: "停住", projects.DONE: "做完（已收尾）", projects.CANCELLED: "已取消"}
DONE_NEXT = ("用户对专项说一句话（负责人话题里、管家转来、网页上）专项就会自动重开；他在专项的某个话题里说话不会重开专项。"
             "告诉用户这一点和你打算怎么做，不要说做不了。")
OWNER_FIRST = ("这个专项是整理专项时把已有的话题收进来建的，建好后用户还没对你说过话、你也还没开过或派过话题："
               "收进来的话题做完不等于专项完成，现在不能收尾。用 project_ask 说清每个话题做到哪、还剩什么、问用户下一步，"
               "然后结束这一轮，等用户下一步；用户在负责人话题里（或经管家转给你）说过话、或你用 project_topic_start、"
               "project_topic_send 派过活之后才能 project_finish。")


def ended_words(record, what) -> str:
    """Why a lead's tool refuses ``what`` in a project that is not active, and what comes next."""
    state = record.get("state")
    words = f"专项现在是{STATE_NAMES.get(state, state)}，不能{what}。"
    if state == projects.DONE:
        return words + DONE_NEXT
    if state == projects.PAUSED:
        return words + "用户在专项里说话或在停住卡上点继续，专项就会重新开始。"
    return words


def active(record, what="这件事") -> None:
    if record.get("state") != projects.ACTIVE:
        raise ValueError(ended_words(record, what))


def handed_out(record) -> bool:
    """Whether the lead opened or fed a topic of ``record``'s project (``acted`` rows with ``start`` or ``send``, HANDED; a row of
    an older release kept one ``what``)."""
    for row in record.get("acted") or ():
        if not isinstance(row, dict):
            continue
        whats = row.get("whats") if isinstance(row.get("whats"), list) else [row.get("what")]
        if any(what in HANDED for what in whats):
            return True
    return False


def finish_gate(record) -> str:
    """'' when the lead may finish ``record``; else why not (``OWNER_FIRST``): a project 整理专项 made of topics that were there
    already (origin ``tidy``), which the owner has not spoken to since (``owner_lead_at``, app/project/project_loop.py owner_spoke:
    his turn in the lead's topic, the butler's project_send, the project's pause card or web page; his word in a member
    topic, ``heard``, is that topic's and does not count) and whose lead has handed out no work (``handed_out``: a stop, an
    answer, an escalation or a question is not). Its topics all done is how it began, not its goal reached (else a project
    split off would be finished by its lead's first wake-up turn). A project the owner started (direct, an upgrade) began
    with his words. W2-C: ``owner_at`` (any word of his in the project) and any ``acted`` row let it through before."""
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    if origin.get("kind") != "tidy" or record.get("owner_lead_at") or handed_out(record):
        return ""
    return OWNER_FIRST


def checklist_gate(state_dir, record) -> tuple:
    """('' , [], []) when the 目标检查表 lets the lead finish ``record`` (协作 off, COVEY_COLLAB: always); else (why not, the
    ids of the items not met, the ids of the 协作 gaps not dealt with), each named: an item open or blocked (only one the owner
    let go is met without its evidence, core/project_checklist.py MET), a ``collab_gap`` receipt the lead has not closed, read
    or not. A project whose lead keeps no checklist is held by its open gaps alone."""
    if not turn_source.enabled():
        return "", [], []
    items, gaps = checklist.unmet(record, project_lead.inbox_items(state_dir, record["id"]))
    if not items and not gaps:
        return "", [], []
    parts = []
    if items:
        parts.append("目标检查表还有没满足的：" + "；".join(
            f"{item['id']}「{cut(item['criterion'], 40)}」{checklist.STATE_WORDS[item['state']]}"
            + (f"（缺口：{cut(item['gap'], 40)}）" if item["gap"] else "") for item in items))
    if gaps:
        parts.append("协作里还有没处理的缺口：" + "；".join(f"{gap['id']}「{cut(gap['text'], 60)}」" for gap in gaps))
    return "，".join(parts) + "。" + FINISH_NEXT, [item["id"] for item in items], [gap["id"] for gap in gaps]


def text_of(args, name="text", limit=project_lead.TEXT, *, strict=False, lines=False) -> str:
    """``args[name]`` on one line, cut to ``limit``; ValueError when empty. ``strict``: one longer is refused instead (what
    the owner is sent whole, project_lead.NOTE_TEXT: a cut one ended mid-sentence in his chat), its length counted in 字 as
    the lead counts them (core/text.py zi_count), and one within it kept whole. ``lines``: its lines kept (core/text.py
    kept_lines), for what the owner reads as Markdown (a note, a finish summary: app/project/project_loop.py report_body); pressed
    on one line it read as one lump in his chat (T1101)."""
    raw = str(args.get(name) or "")
    text = kept_lines(raw) if lines else " ".join(raw.split())
    if not text:
        raise ValueError(f"{name} 不能为空")
    if strict:
        if zi_count(text) > limit:
            raise ValueError(overlong(name, text, limit))
        return text
    return text[:limit]


def overlong(name, text, limit) -> str:
    """Why ``text`` (over ``limit`` 字, zi_count) is refused: by how much, how 字 are counted, and its longest lines with
    theirs, so the lead cuts those once and copies the rest."""
    return limits.overlong_message(name, text, limit, OVERLONG_ROWS)


def acted(env, pid, request, what, *, reuse="") -> None:
    """Note what the lead's turn ``request.job_key`` did (dispatch, stop, answer, escalate, ask, close_ask, checklist,
    goal, memory, style): one row a turn, ``{job, whats, at}``, each kind once in the order done. Read by
    ``project_loop.busy_turn`` and ``project_tools.finish_gate``."""
    key = str(getattr(request, "job_key", "") or "")
    if not key:
        return

    def change(data):
        rows = data.get("acted")
        rows = data["acted"] = rows if isinstance(rows, list) else []
        row = next((row for row in rows if isinstance(row, dict) and row.get("job") == key), None)
        if row is None:
            row = {"job": key, "whats": [], "at": time.time()}
            rows.append(row)
        whats = row.get("whats") if isinstance(row.get("whats"), list) else [row["what"]] if row.get("what") else []
        row["whats"] = whats if what in whats else [*whats, what]
        if reuse:
            reuses = row.get("reuses") if isinstance(row.get("reuses"), list) else []
            row["reuses"] = [*reuses, reuse]
        row.pop("what", None)
        del rows[:-ACTED_KEPT]
    projects.update(env.state_dir, pid, change)


def unforged(text):
    """``text`` (the lead's words for a topic) with each line that starts with "[Bridge" set after FORGED: a topic believes only
    the Bridge's own head note (WAVE12 C4, RT-3). Anything but a string as it is."""
    if not isinstance(text, str) or "[Bridge" not in text:
        return text
    return "\n".join(FORGED + line if line.lstrip().startswith("[Bridge") else line for line in text.split("\n"))


def approved(env, pid, record, request, topic, words) -> tuple:
    """Read-only check of the call's ``approval`` before mutating membership; (None, '') when absent."""
    given = " ".join(str(request.args.get("approval") or "").split())
    if not given:
        return None, ""
    row, why = project_approvals.check(record, given, project_approvals.named_commits(*words), topic=topic,
                                       request=str(getattr(request, "id", "") or ""), state_dir=env.state_dir)
    if row is None:
        raise ValueError(why)
    return row, project_approvals.line(row)


def claim_approval(env, pid, request, topic, words) -> tuple:
    """Atomically validate and consume the call's ``approval`` under the project record lock before dispatch."""
    given = " ".join(str(request.args.get("approval") or "").split())
    if not given:
        return None, ""
    row, why = project_approvals.claim(env.state_dir, pid, given, project_approvals.named_commits(*words), topic=topic,
                                       job=str(request.job_key or ""), request=str(getattr(request, "id", "") or ""))
    if row is None:
        raise ValueError(why)
    return row, project_approvals.line(row)


def spoke_note(record, row) -> str:
    """The reminder when the owner spoke in the project after he approved ``row`` (it does not refuse)."""
    return (" 注意：用户在同意之后又在专项里说过话，确认他没改口再派。" if row is not None and project_approvals.spoke_since(record, row)
            else "")


def handed_args(args, keep_out=("action", "item", "approval")) -> dict:
    """The lead's arguments as app/butler/butler_topics.py takes them: without ``keep_out`` and any of the Bridge's own (``_``…), its
    words ``unforged``."""
    return {key: unforged(value) if key in ("prompt", "text", "note") else value
            for key, value in args.items() if key not in keep_out and not str(key).startswith("_")}


def place_of(record, args) -> tuple:
    """(action id, item id) a topic's ``action`` and ``item`` name, each '' when not given; ValueError when the ids are not the
    record's (``project_actions.check``), or 协作 is off (then there is no 简报: the call is refused, as nothing has been done)."""
    action, item = (" ".join(str(args.get(name) or "").split()) for name in ("action", "item"))
    if not (action or item):
        return "", ""
    if not turn_source.enabled():
        raise ValueError(BRIEF_OFF)
    project_actions.check(record, action, item)
    return action, item


def hang(env, pid, topic, request, place) -> str:
    """The words to add to the answer once ``topic`` is a member: it is put on the action and the item ``place`` (``place_of``) in
    the record, under its lock. '' when ``place`` names none."""
    action, item = place
    if not (action or item):
        return ""
    found = []

    def change(data):
        found[:] = project_actions.attach(data, topic, action, item, job=str(request.job_key or ""))
    projects.update(env.state_dir, pid, change)
    done, full = found
    return (f" 已挂到 {'、'.join(done)}。" if done else "") + (f" 没挂上：{'；'.join(full)}。" if full else "")


REPORT_LINE_ZI = reply_check.REPORT_LINE_ZI
REPORT_LINE_DETAILS = reply_check.REPORT_LINE_DETAILS
REPORT_LINE_BRACKETS = reply_check.REPORT_LINE_BRACKETS
REPORT_DETAILS = reply_check.REPORT_DETAILS
REPORT_BRACKETS = reply_check.REPORT_BRACKETS
PLAIN_WORDS = reply_check.PLAIN_WORDS
_bad_tone_words = reply_check.bad_tone_words
plain_word_swaps = reply_check.plain_word_swaps
report_fix = reply_check.report_fix


def project_topic_start(env, request):
    pid, record = lead(env, request)
    active(record, "开新话题")
    tone = reply_check.handoff_fix(
        (request.args.get("prompt"), request.args.get("title")),
        prompt_text=str(request.args.get("prompt") or ""),
        check_pressure=True,
    )
    if tone:
        return reply(False, f"没有开出话题：{tone}", refused="tone")
    place = place_of(record, request.args)
    req_id = str(getattr(request, "id", "") or "")
    try:
        row, head = claim_approval(env, pid, request, "", (request.args.get("prompt"), request.args.get("title")))
    except ValueError as exc:
        return reply(False, f"没有开出话题：{exc}", refused="approval")
    args = {**handed_args(request.args), "user_requested": request.args.get("user_requested") is True,
            **({APPROVAL: head} if head else {})}
    try:
        answer = butler_topics.topic_start(env, dataclasses.replace(request, args=args))
    except Exception:
        if row is not None:
            project_approvals.release(env.state_dir, pid, row["id"], request=req_id)
        raise
    topic = answer.get("data", {}).get("topic_id")
    if topic and answer.get("data", {}).get("repeated") is True:
        if row is not None:
            project_approvals.release(env.state_dir, pid, row["id"], request=req_id)
        return answer
    if topic:
        if row is not None:
            project_approvals.bind_topic(env.state_dir, pid, row["id"], topic, request=req_id)
        projects.add_member(env.state_dir, pid, topic)  # Again for a request that ran before: once only.
        answer = {**answer, "text": answer["text"] + hang(env, pid, topic, request, place)
                  + handoff_echo(answer, request)
                  + used_note(record, row)}
        acted(env, pid, request, "start")
        lead_thread.handed(env, pid, request, topic, "start")
    elif row is not None:
        project_approvals.release(env.state_dir, pid, row["id"], request=req_id)
    return answer if answer.get("ok") else {**answer, "text": "没有开出话题：" + answer["text"]}


def used_note(record, row) -> str:
    """The words to add to the answer once the approval ``row`` (None: nothing) has been claimed and carried."""
    if row is None:
        return ""
    label = project_approvals.KIND_LABELS.get(str(row.get("kind") or project_approvals.DEPLOY), "高风险操作")
    return f" 已带上{label}授权（凭证 {row['id']}，Bridge 写在交接说明开头）。" + spoke_note(record, row)


def reworked(env, pid, record, request, topic, reuse, item) -> None:
    """Note in the project's rework log (core/project_checklist.py note_rework) that the lead's send to ``topic`` was the
    same work again (``reuse``), for ``item`` when the call named one, else for the items the topic is on. The send went
    out already: a log that cannot be written costs a log line, not the call."""
    items = (item,) if item else tuple(entry["id"] for entry in checklist.items(record) if topic in checklist.topics_of(entry))
    try:
        checklist.note_rework(env.state_dir, pid, checklist.Rework(at=time.time(), topic=topic, items=items, reuse=reuse,
                                                                   job=str(request.job_key or "")))
    except OSError as exc:
        env.runtime.log(f"rework log not written project={pid[:8]} topic={topic[:8]}: {type(exc).__name__}")


def _reuse_guard(env, app, ctx, chat, topic, delivery, reuse) -> str:
    """Refusal text when ``project_topic_send`` tries to steer without fix, interrupt auto-retry, or pile onto a heavy topic."""
    state = Path(env.state_dir)
    label = topic_label(state, topic) or topic[:8]
    live = butler_topics.live_turn(app, ctx, chat)
    stage = app.steering.steer_stage(live) if live is not None else "ended"
    open_jobs = app.runtime.jobs.open_in_topic(topic, chat) if getattr(app, "runtime", None) else ()
    queued_override = max(0, len(open_jobs) - 1) if open_jobs else None
    load = project_lead.topic_load(state, topic, queued_override=queued_override)
    if load["auto_retry"] and not reuse:
        return (f"没有发给 {label}：它刚停住并已排自动重试，现在发消息会顶掉重试。"
                "要等它自动接着做就先别发；要并行做另一件事用 project_topic_start；"
                "确定要改由这次接手，补填 reuse（rework / fix / same_change）后再发。")
    if delivery == "steer" and stage not in ("queued", "paused", "ended") and live is not None:
        if reuse != "fix":
            return (f"没有发给 {label}：任务 #{live.job_id} 正在跑，delivery=steer 会直接打断当前执行（Antigravity 会停掉并重启）。"
                    "只是排下一轮请去掉 delivery 或写 delivery=queue；另一件事请用 project_topic_start；"
                    "确属中途纠偏请同时填 delivery=steer 与 reuse=fix。")
        if load["steers"] >= project_lead.HEAVY_STEERS:
            return (f"没有发给 {label}：任务 #{live.job_id} 本轮已补充 {load['steers']} 次，继续中途插话容易反复打断当前任务。"
                    "请改用默认 delivery=queue 排到下一轮、用 project_topic_start 另开话题，或用 project_topic_stop 停掉后重开。")
    if load["heavy"] and not reuse:
        why = "、".join(load["reasons"])
        fork_hint = "（或它停下后用 project_topic_fork 带旧背景分叉）" if live is not None else "，或用 project_topic_fork 带旧背景分叉"
        return (f"没有发给 {label}：这个话题负载较重（{why}），默认不再继续追加，避免不同任务堆进同一话题。"
                f"另一件独立事请用 project_topic_start 新开并行话题{fork_hint}；"
                "确属同一件事的返工、纠偏或续改未合入改动，补填 reuse（rework / fix / same_change）后重试（本次未收话题、未消耗授权凭证）。")
    return ""


def project_topic_send(env, request):
    pid, record = lead(env, request)
    active(record, "给话题加话")
    tone = reply_check.handoff_fix(
        (request.args.get("text"), request.args.get("note")),
        prompt_text=str(request.args.get("text") or ""),
        check_pressure=True,
    )
    if tone:
        return reply(False, f"没有转：{tone}", refused="tone")
    raw_delivery = str(request.args.get("delivery") or "").strip().lower()
    delivery = raw_delivery or "queue"
    if delivery not in SEND_DELIVERIES:
        return reply(False, f"没有转：delivery 只能是 queue 或 steer，收到“{raw_delivery}”。")
    reuse = str(request.args.get("reuse") or "").strip().lower()
    if reuse and reuse not in REUSE_REASONS:
        return reply(False, f"没有转：reuse 只能是 rework、fix 或 same_change，收到“{reuse}”。")
    place = place_of(record, request.args)
    chat = env.chat()
    found = butler_topics.find_topic(env, chat, request.args.get("thread"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, topic_data = found
    topic = ctx.topic_id
    held, stopped = owner_held(env, request, record, topic, chat)
    if held:
        return reply(False, held, refused="owner_stopped")
    spent = spent_quota(env, topic, topic_data)
    if spent:
        return reply(False, spent)
    wrong = choice_error(request.args.get("attachments"))
    if wrong:  # Before an ordinary topic is taken in for nothing.
        return reply(False, wrong)
    words = (request.args.get("text"), request.args.get("note"))
    req_id = str(getattr(request, "id", "") or "")
    try:
        approved(env, pid, record, request, topic, words)
    except ValueError as exc:
        return reply(False, f"没有转：{exc}", refused="approval")
    guard = _reuse_guard(env, app, ctx, chat, topic, delivery, reuse)
    if guard:
        return reply(False, guard, refused="reuse")
    if topic not in (record.get("threads") or ()):
        refused = take_in(env, chat, pid, topic, request.args.get("text"))
        if refused:
            return reply(False, refused)
    try:
        row, head = claim_approval(env, pid, request, topic, words)
    except ValueError as exc:
        return reply(False, f"没有转：{exc}", refused="approval")
    args = {"topic": topic, "text": unforged(request.args.get("text")), "note": unforged(request.args.get("note")),
            "delivery": delivery, "attachments": request.args.get("attachments"), "memory": request.args.get("memory"),
            **({"_reuse": reuse} if reuse else {}),
            **({APPROVAL: head} if head else {})}
    try:
        answer = butler_topics.topic_send(env, dataclasses.replace(request, args=args))
    except Exception:
        if row is not None:
            project_approvals.release(env.state_dir, pid, row["id"], request=req_id)
        raise
    if answer.get("ok"):
        answer = {**answer, "text": answer["text"] + hang(env, pid, topic, request, place)
                  + handoff_echo(answer, request)
                  + used_note(record, row)
                  + (OWNER_LET_GO if stopped is not None else "")}
        acted(env, pid, request, "send", reuse=reuse)
        if reuse:
            reworked(env, pid, record, request, topic, reuse, place[1])
        what = "queue" if answer.get("data", {}).get("queued") else "send"
        lead_thread.handed(env, pid, request, topic, what)
    elif row is not None:
        project_approvals.release(env.state_dir, pid, row["id"], request=req_id)
    return answer


def project_topic_fork(env, request):
    pid, record = lead(env, request)
    active(record, "分叉话题")
    tone = reply_check.handoff_fix(
        (request.args.get("prompt"), request.args.get("title")),
        prompt_text=str(request.args.get("prompt") or ""),
        check_pressure=True,
    )
    if tone:
        return reply(False, f"没有分叉：{tone}", refused="tone")
    if " ".join(str(request.args.get("approval") or "").split()):
        return reply(False, "没有分叉：project_topic_fork 不支持带授权凭证，请用 project_topic_send 给已授权话题派活，或用 project_topic_start 另开话题。",
                     refused="approval")
    place = place_of(record, request.args)
    chat = env.chat()
    found = butler_topics.find_topic(env, chat, request.args.get("thread"))
    if isinstance(found, str):
        return reply(False, found)
    source_topic = found[1].topic_id
    if source_topic not in (record.get("threads") or ()) or butler.is_lead(source_topic, chat):
        label = topic_label(Path(env.state_dir), source_topic) or source_topic[:8]
        return reply(False, f"{label} 不是这个专项的成员话题，不能从这里分叉。")
    args = {"topic": source_topic, "title": request.args.get("title"),
            "prompt": unforged(request.args.get("prompt")), "memory": request.args.get("memory"),
            **({"attachments": request.args["attachments"]} if "attachments" in request.args else {})}
    answer = butler_topics.topic_fork(env, dataclasses.replace(request, args=args))
    topic = answer.get("data", {}).get("topic_id")
    if topic:
        projects.add_member(env.state_dir, pid, topic)
        answer = {**answer, "text": answer["text"] + hang(env, pid, topic, request, place)}
        acted(env, pid, request, "fork")
        lead_thread.handed(env, pid, request, topic, "fork")
    return answer if answer.get("ok") else {**answer, "text": "没有分叉：" + answer["text"]}


# T990: the owner stopped a topic himself, and its lead handed it the next turn as if nothing had happened (AgentDock keeps a
# stop of the user's apart, and its main session never starts such a one again).
OWNER_STOPPED = ("没有发给 {label}：它最近的任务（#{job}）是用户亲手停的，负责人不能自己叫醒它。要它接着做，先用 project_ask 问用户"
                 "（写明为什么要接着做、接着做什么）；用户答了以后，在他的回答续接的那一轮里再用 project_topic_send。")
OWNER_LET_GO = " 它最近的任务是用户亲手停的，这次是按用户的话接着做；回复里说清是哪句话让它接着做的。"


def owner_in(state, job_key) -> bool:
    """Whether the owner is in the lead's turn ``job_key``: its words are his (core/turn_source.py ``level``: his message in
    the lead's topic or on the web page, the butler's project_send of his message, the continuation of his answer to the
    lead's question), or his words went into it (app/project/project_loop.py ``present``: his supplement to a wake-up, a wake-up
    of his own start)."""
    from covey.app.project import project_loop

    job = find_job_record(Path(state), str(job_key or "")) or {}
    return bool(job) and (turn_source.level(job) == turn_source.LEVEL_OWNER or project_loop.present(state, job))


def stopped_at(job) -> float:
    """When the owner stopped the task of record ``job``: his request to stop it, else its end."""
    from covey.core.board_read import ended_at
    from covey.core.state import epoch_seconds

    return epoch_seconds(job.get("cancel_requested_at")) or ended_at(job)


def owner_held(env, request, record, topic, chat) -> tuple:
    """(why the lead may not hand ``topic`` work now, the record of the task the owner stopped): its latest task was stopped
    by the owner himself (core/jobs.py stopped_by_owner) and he has not let it go on since. He has when the lead's turn is
    one he is in (``owner_in``), or when his stop was the whole project's (停止专项 on its card or page, ``by`` project) and he
    spoke to the project after it (``owner_lead_at``: his 继续, his turn). ('', None) when the owner stopped none of it;
    ('', its record) when he let it go on."""
    state = Path(env.state_dir)
    stopped = stopped_by_owner(topic_job_records(state, topic, chat_id=chat))
    if stopped is None:
        return "", None
    if owner_in(state, request.job_key):
        return "", stopped
    if stopped.get("cancel_requested_by") == "project" and float(record.get("owner_lead_at") or 0) > stopped_at(stopped):
        return "", stopped
    label = topic_label(state, topic) or topic[:8]
    return OWNER_STOPPED.format(label=label, job=stopped.get("job_id") or "?"), stopped


def handoff_echo(answer, request) -> str:
    """Explicitly report carried owner words length and attachments in the dispatch receipt so omissions are visible."""
    data = answer["data"] if isinstance(answer, dict) and isinstance(answer.get("data"), dict) else None
    meta = data.get("handed") if data is not None else None
    if not isinstance(meta, dict):
        return ""
    words_chars = int(meta["words_chars"] or 0) if "words_chars" in meta else 0
    raw_atts = meta["attachments"] if "attachments" in meta else ()
    attachments = [str(name) for name in raw_atts or () if name]
    parts = []
    if words_chars > 0:
        parts.append(f"用户原话 {words_chars} 字")
    if attachments:
        parts.append(f"附件 {len(attachments)} 个（{'、'.join(attachments[:5])}"
                     + (f" 等共 {len(attachments)} 个" if len(attachments) > 5 else "") + "）")
    elif request.args.get("attachments") in ("none", [], ["none"]):
        parts.append("已按要求跳过附件")
    return f" 已透传：{'，'.join(parts)}。" if parts else ""


def spent_quota(env, topic, data) -> str:
    """Why work is not sent to ``topic`` (its topic.json ``data``) now: the gateway quota its model draws on is spent
    until its reset (core/quota_hold.py held), so its turn would only fail; '' when it is not."""
    state = Path(env.state_dir)
    found = quota_hold.held(state, data.get("harness_id"), data.get("model"))
    if found is None:
        return ""
    gateway, hold = found
    return quota_hold.send_words(gateway, hold, topic_label(state, topic) or topic[:8], data.get("model"))


def take_in(env, chat, pid, topic, text) -> str:
    """An ordinary topic the lead gives work to joins the project first: app/project/project_members.py
    join_topic, its running turn and the question it waits on left as they are. '' when it joined; else why it cannot (a lead's,
    another project's, the butler's, one the owner took out of a project)."""
    from covey.app.project.project_members import join_topic, wanted_topics

    state = Path(env.state_dir)
    label = topic_label(state, topic) or topic[:8]
    joins, refused = wanted_topics(env, chat, [topic])
    if refused or joins != [topic]:
        why = refused[0]["why"] if refused else "不是用户私聊里的普通话题"
        return f"{label} {why}，不能从这里给它加话。"
    if proposals.never_auto(state, topic):
        return f"{label} 被用户移出过专项，不能从这里收进来；要它做事，请用户自己决定。"
    try:
        join_topic(state, pid, topic, why=f"负责人给它加话：{' '.join(str(text or '').split())[:60]}", by="lead", log=env.runtime.log)
    except (ValueError, KeyError) as exc:
        return f"{label} 收不进这个专项：{exc}。"
    tidy = getattr(env, "tidy", None)
    if tidy is not None:
        tidy.show_joined(topic, pid)
    return ""


STOP_NOTE = "负责人按用户的意思停了这个话题"


def stop_topic(env, app, ctx, chat, request, *, by, reason, note) -> tuple:
    """(tasks asked to stop, questions or waiting turns put away, launch cards closed, wake-ups to come taken back) of stopping
    the topic of ``ctx`` for the owner: its queued and running tasks
    (app/project/project_clicks.py ``stop_tasks``, forwarded to the task runner as a stop on the card is, ``by`` who stopped them:
    core/jobs.py STOP_SOURCES), then the question it waits on and its waiting turn, as a switch of configuration voids them
    (app/binding.py ``retire_open_questions``, here ``cancelled`` for ``reason`` with ``note`` and the call's ``why``, which
    the stopped tasks' records keep too: ``cancel_why``), then
    its launch cards not started yet, then what would wake it later (``put_off``). A project's lead (``project_topic_stop``)
    and the butler (app/butler/butler_tools.py topic_stop) stop a topic so. No lock is held across a call."""
    from covey.app import binding
    from covey.app.project import project_clicks
    from covey.app.launch.launch import close_open_launches
    from covey.core.store import directory_store

    topic = ctx.topic_id
    why = " ".join(str(request.args.get("why") or "").split())
    if len(why) > limits.STOP_WHY_CHARS:
        why = why[:limits.STOP_WHY_CHARS - 1] + "…"
    # The why goes into the stopped tasks' records too (core/jobs.py cancel_why): the top level's relay of a lead's stop and
    # the 看板 say it (app/butler/relay_stops.py, core/board_read.py ended_line).
    stopped = project_clicks.stop_tasks(app.controls, ctx, [topic], chat, f"{reason.replace('_', '-')}-{request.id}", by=by,
                                        why=why)
    # What is put away is counted first (retire_open_questions returns nothing): an idle topic has none, and says so.
    asks = sum(1 for _, row in directory_store(ctx.state_dir / "questions").query(topic_id=topic, chat_id=chat)
               if row.get("status") in binding.OPEN_FOR_THE_OWNER)
    waiting = sum(1 for _, row in directory_store(ctx.state_dir / "jobs").query(topic_id=topic, chat_id=chat)
                  if row.get("status") == "waiting_user" and row.get("key"))
    retired = max(asks, waiting)
    binding.retire_open_questions(env.topics, app, ctx, chat, reason=reason, job_status="cancelled", by=by,
                                  message=note + (f"：{why}" if why else ""))
    collab_part = getattr(env, "collab", None)
    if collab_part is not None and hasattr(collab_part, "stop_topic"):
        collab_part.stop_topic(ctx, chat, topic, by=by)
    return stopped, retired, close_open_launches(ctx, chat, getattr(env, "messenger", None), note), put_off(env, app, ctx, chat)


from covey.app.project.lead_harness import put_off  # noqa: F401 - re-exported for web_ops and callers


def project_topic_stop(env, request):
    """Stop one member topic for the owner (``stop_topic``, the reason ``lead_stop``). The topic stays in the project's list
    and counts as ended."""
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "停话题"))
    chat = env.chat()
    found = butler_topics.find_topic(env, chat, request.args.get("thread"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, _ = found
    topic = ctx.topic_id
    label = topic_label(Path(env.state_dir), topic) or topic[:8]
    if topic not in (record.get("threads") or ()):
        return reply(False, f"{label} 不是这个专项的话题，不能从这里停它。")
    stopped, retired, launches, later = stop_topic(env, app, ctx, chat, request, by="lead", reason="lead_stop", note=STOP_NOTE)
    acted(env, pid, request, "stop")
    lead_thread.handed(env, pid, request, topic, "stop")
    cards = (f"，没开工的启动卡收掉 {launches} 张" if launches else "") + (f"，排着的自动重试取消 {later} 个" if later else "")
    return reply(True, f"已停掉 {label}：请 {stopped} 个任务停下（在跑的命令可能要过一会儿才停），等用户回答的问题已收掉{cards}；"
                 "它仍记在专项里、算结束。要接着做，用 project_topic_send。", stopped=stopped, retired=retired, launches=launches,
                 later=later, topic_id=topic)


def project_note(env, request):
    pid, record = lead(env, request)
    args = request.args
    if args.get("kind") == project_lead.ASK:
        # W0-2's ask (a session that began before W1-A): asked as a question card, one release more; then taken out.
        return project_ask(env, dataclasses.replace(request, args={
            "summary": text_of(args), "questions": [{"id": "ask", "question": text_of(args), "kind": ask_kinds.OTHER}]}))
    kind = args.get("kind") if args.get("kind") in KINDS else "note"
    report, decision = args.get("report") is True, args.get("decision") is True
    # The note keeps its lines (the owner reads it as Markdown, app/project/project_loop.py report_body); every reader that shows one
    # line presses it there (project_facts.newest_note, project_lead.outcome_line, the decision log's copy below).
    text = text_of(args, limit=project_lead.NOTE_TEXT, strict=True, lines=True)
    if report:
        bad, fix = _bad_tone_words((text,), check_pressure=False), report_fix(text)
        if bad or fix:
            said = f"正文带有禁用的旧称呼或黑话（{'、'.join(bad)}），请改成平实的日常中文。" if bad else ""
            return reply(False, f"没有记下汇报：{said}{fix}改好再调一次。", refused="tone")
    item = project_lead.entry(text, limit=None, lines=True, report=report, kind=kind, job=request.job_key,
                              **({"feishu_deduped": False} if report else {}))  # Held by text_of.

    def change(data):
        # The decision log's copy keeps project_lead.TEXT on one line (cut): every turn's pack carries the latest DECISIONS of them.
        logged = {**item, "text": cut(item["text"], project_lead.TEXT), "report": False}
        for field, row, kept in (("notes", item, project_lead.NOTES_KEPT),
                                 *((("decisions", logged, project_lead.DECISIONS_KEPT),) if decision else ())):
            rows = data.get(field)
            rows = data[field] = rows if isinstance(rows, list) else []
            rows.append(row)
            del rows[:-kept]
    projects.update(env.state_dir, pid, change)
    shown = ("，Bridge 会按风格把这句原文发给用户" if project_lead.reportable(record.get("style"), kind)
             else "，按风格不会打扰用户") if report else ""
    return reply(True, f"已记在专项卡上{shown}" + ("；也记进了决定日志" if decision else "") + "。", id=item["id"], report=report)


def _words(value, limit=0) -> str:
    text = value.strip() if isinstance(value, str) else ""
    return text[:limit] if limit else text


def ask_question(raw, index) -> dict:
    """One question of ``project_ask`` as a card takes it (core/checkpoint.py normalize_questions keeps the rest); ValueError
    saying what is wrong with it."""
    where = f"第 {index} 题"
    if not isinstance(raw, dict):
        raise ValueError(f"{where}要是一个对象（id、question、kind…）")
    qid, words, kind = " ".join(str(raw.get("id") or "").split()), _words(raw.get("question"), 500), raw.get("kind")
    if not qid or not words:
        raise ValueError(f"{where}要有 id 和 question")
    if kind not in ask_kinds.QUESTION_KINDS:
        raise ValueError(f"{where}的 kind 只能是 {'、'.join(ask_kinds.QUESTION_KINDS)} 之一")
    made = {"id": qid, "question": words, "kind": kind}
    for name, limit in (("header", 40), ("context", 300)):
        if _words(raw.get(name)):
            made[name] = _words(raw.get(name), limit)
    if raw.get("multiple") is True:
        made["multiple"] = True
    options, labels = [], set()
    for option in raw.get("options") or () if isinstance(raw.get("options"), list) else ():
        label = _words(option.get("label"), 100) if isinstance(option, dict) else _words(option, 100)
        if not label or label in labels:
            continue
        labels.add(label)
        item = {"label": label}
        if isinstance(option, dict) and _words(option.get("description")):
            item["description"] = _words(option.get("description"), 200)
        if isinstance(option, dict) and isinstance(option.get("grants_approval"), bool):
            item["grants_approval"] = option["grants_approval"]
        options.append(item)
    if options:
        made["options"] = options
    plan = raw.get("deploy")
    if kind == project_approvals.DEPLOY:
        if not isinstance(plan, dict) or not options:
            raise ValueError(f"{where}的 kind 是 deploy：要给选项（同意的那项可标 grants_approval）并填 deploy（commits、target）")
        commits = project_approvals._strings(plan.get("commits"))
        target = cut(" ".join(str(plan.get("target") or "").split()), 200)
        if not commits or not target:
            raise ValueError(f"{where}的 kind 是 deploy：deploy 必须填非空 commits 和 target")
        made["deploy"] = {"commits": commits, "topics": project_approvals._strings(plan.get("topics")), "target": target}
    elif kind in ask_kinds.HIGH_RISK and isinstance(raw.get("approval"), dict):
        scope = raw["approval"]
        made["approval"] = {"topics": project_approvals._strings(scope.get("topics")),
                            "target": cut(" ".join(str(scope.get("target") or "").split()), 200)}
    return made


def pending_asks(state_dir, topic) -> list:
    """The lead's questions still waiting for the owner in its topic ``topic``: each pending question record's questions whose
    origin is ASK_ORIGIN, oldest first (a later one of the same id replaces it)."""
    records = sorted((record for _, record in directory_store(Path(state_dir) / "questions").query(topic_id=topic, status="pending")
                      if record.get("origin") == ASK_ORIGIN),
                     key=lambda record: (int(record.get("job_id") or 0), record.get("created_at") or 0))
    return [dict(question) for record in records for question in record.get("questions") or () if isinstance(question, dict)]


def merged(*groups) -> list:
    """The questions of ``groups`` in order, one per id: a later one of the same id takes the earlier one's place."""
    found = {}
    for group in groups:
        for question in group:
            found[str(question.get("id") or "")] = question  # A dict keeps the place the id first took.
    return list(found.values())


def project_ask(env, request):
    """Ask the owner (WAVE12 C4): the questions go into the lead turn's checkpoint, under its lock, with the lead's questions
    still pending and those an earlier call of this turn wrote (``merged``, at most ASK_MAX); the turn ends waiting for him and
    the card is made at its end (app/turns/runs.py). Nothing is sent from here."""
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "问用户"))  # Its card would wait on a project that is over (app/project/project_end.py).
    raw = request.args.get("questions")
    if not isinstance(raw, list) or not raw:
        raise ValueError("questions 不能为空：至少一题")
    if len(raw) > ASK_MAX:
        raise ValueError(f"一次最多问 {ASK_MAX} 题：合并或删掉不急的")
    asked = [ask_question(question, index) for index, question in enumerate(raw, 1)]
    if len({question["id"] for question in asked}) != len(asked):
        raise ValueError("这几题的 id 有重复")
    state = Path(env.state_dir)
    job = find_job_record(state, request.job_key) or {}
    older = pending_asks(state, str(job.get("topic_id") or ""))
    path = checkpoint_file(state, request.job_key)
    summary = _words(request.args.get("summary"), 200)
    ask_texts = [summary]
    for item in asked:
        ask_texts.extend((item.get("header"), item.get("question"), item.get("context")))
        for opt in item.get("options") or ():
            ask_texts.extend((opt.get("label"), opt.get("description")))
    tone = reply_check.tone_fix(ask_texts, check_pressure=False)
    if tone:
        return reply(False, f"没有记下问题：{tone}改好再调一次。", refused="tone")
    # A card of small choices whose recommended option says no cost goes back once a turn (core/question_gate.py); the
    # five high-risk kinds never do. No plan is looked for: a lead's turn is woken by its project, not asked for a plan in
    # a new session.
    bounce = None if job.get(question_gate.FIELD) else question_gate.check(asked)
    if bounce is not None:
        upsert_job_record(state, request.job_key, **{question_gate.FIELD: {"reasons": list(bounce.reasons), "how": "refused"}})
        return reply(False, "没有记下问题：" + bounce.prompt(question_gate.LEAD), refused=bounce.reasons[0])
    with resource_lock("checkpoint", path):
        cp = read_checkpoint(path)
        current = [q for q in cp.get("questions") or () if isinstance(q, dict)] if cp.get("origin") == ASK_ORIGIN else []
        questions = merged(older, current, asked)
        if len(questions) > ASK_MAX:
            ids = "、".join(q["id"] for q in merged(older, current))
            raise ValueError(f"连同还没答的（{ids}）一共 {len(questions)} 题，超过 {ASK_MAX} 题：先精简，"
                             "或用同一个 id 改写旧题；用户已在别处定了、或已经过时的旧卡，先用 project_ask_close 收掉")
        question = summary or (cp.get("question") if current else "") or questions[0]["question"]
        cp.update(requires_user=True, origin=ASK_ORIGIN, questions=questions, question=question)
        write_private_text(path, json.dumps(cp, ensure_ascii=False))
    acted(env, pid, request, "ask")
    kept = [q["id"] for q in older if q["id"] in {question["id"] for question in questions}]
    return reply(True, f"已记下 {len(questions)} 题，这一轮结束时 Bridge 发问题卡给用户（任何汇报风格都发，进“等你”）"
                 + (f"；还没答的 {'、'.join(kept)} 并进了这张卡，旧卡会收起" if kept else "")
                 + "。不用在回复里再问一遍；用户答了会接着叫你。", questions=[q["id"] for q in questions])

def project_ask_close(env, request):
    """Close a card of the lead's own project_ask the owner settled elsewhere (his private chat through the butler, the page,
    a document) or the work made moot (T1043): the question record cancelled (``lead_closed``, the call's ``reason`` on the
    card), its card redrawn, the lead's turn waiting on it continued. No answer and no approval comes of it
    (app/project/project_approvals.py reads answers only); ``token`` names the card, needed when there are two or more."""
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "收问题卡") + "专项结束时没答的问题卡已经自动收起了。")
    why = text_of(request.args, "reason", limit=120)
    opened = project_end.lead_asks(env.state_dir, record)
    if not opened:
        return reply(True, "你没有还在等用户回答的问题卡，没有要收的。", closed=0)
    token = str(request.args.get("token") or "").strip().removeprefix("ask:").strip()
    if token:
        target = next((row for row in opened if row.get("token") == token), None)
        if target is None:
            raise ValueError(f"你还在等答的问题卡里没有 {token}：现在是 {'、'.join(row['token'] for row in opened)}")
    elif len(opened) == 1:
        target = opened[0]
    else:
        listed = "；".join(f"{row['token']}（{len(row.get('questions') or ())} 题）" for row in opened)
        raise ValueError(f"有 {len(opened)} 张问题卡还在等答，写 token 说收哪张：{listed}")
    from covey.app import binding

    app, ctx = project_end.lead_app(Path(env.state_dir), str(record["lead_topic_id"]), getattr(env, "topics", None))
    teller = env.topics if getattr(getattr(env, "topics", None), "runtime", None) is not None else env
    closed = binding.retire_open_questions(teller, app, ctx, str(record["chat_id"]), reason="lead_closed",
                                           message="负责人收起了这组问题：" + why, tokens={target["token"]}, note=why)
    if not closed:
        return reply(False, f"问题卡 {target['token']} 刚被回答或收起了，没有改。", closed=0)
    acted(env, pid, request, "close_ask")
    return reply(True, f"已收起问题卡 {target['token']}（{len(target.get('questions') or ())} 题），它不在用户的“等你”里了；"
                 "这不算用户的回答，也不算同意或授权：还要他定的，用 project_ask 再问。", closed=1, token=target["token"])


def project_ask_butler(env, request):
    """Hand an out-of-project derived request from a project's lead directly to the butler: only in the owner's own direct
    turn (Feishu/web/talk/question-card answer, checked by app/butler/butler_asks.py direct), never in a wake-up, butler
    relay, revisit or automatic retry. Writes ``ask_butler`` into the lead turn's checkpoint under its lock (same pattern as
    project_ask; the lead keeps its read-only sandbox with no checkpoint contract), and after_job -> butler_asks.collect
    hands it on once the turn ends well. Phase 1 refuses ``back: true`` (no automatic hand-back)."""
    pid, record = lead(env, request)
    if not butler_asks.enabled():
        raise ValueError("管家现在没有开，没法转交管家；请让用户直接在私聊里对管家说")
    if request.args.get("back"):
        raise ValueError("负责人转交管家首期不支持自动交回（back），请去掉 back 再转交")
    state = Path(env.state_dir)
    job = find_job_record(state, request.job_key) or {}
    access = getattr(getattr(env, "runtime", None), "access", None)
    if not job or access is None or not butler_asks.direct(job, access, state):
        raise ValueError("只有用户亲自发言或答问题卡的这一轮才能转交管家；叫醒轮、话题回执、管家转来或自动重试的轮次不能转交")
    topic = str(job["topic_id"])
    chat = str(record["chat_id"])
    if not butler_asks.topic_ok(state, topic, chat, access):
        raise ValueError("当前会话没有开启管家，没法转交管家")
    raw_ask = " ".join(str(request.args.get("ask") or "").split())
    raw_why = " ".join(str(request.args.get("why") or "").split())
    if not raw_ask:
        raise ValueError("ask 不能为空：用用户的说法写清楚要管家办什么")
    if not raw_why:
        raise ValueError("why 不能为空：一句说明为什么本专项办不了、要转给管家")
    parsed = butler_asks.wanted({butler_asks.FIELD: {
        "ask": raw_ask, "why": raw_why, "background": str(request.args.get("context") or ""),
    }})
    if not parsed:
        raise ValueError("ask 不能为空：用用户的说法写清楚要管家办什么")
    parsed.pop("back", None)
    if butler_asks.handed_before(state, topic, parsed["ask"], time.time()):
        return reply(True, "同一件事近期已经转交给管家了，这次不再重复转交。", ask=parsed["ask"], duplicate=True)
    path = checkpoint_file(state, request.job_key)
    with resource_lock("checkpoint", path):
        cp = read_checkpoint(path)
        replaced = bool(butler_asks.wanted(cp))
        cp[butler_asks.FIELD] = parsed
        write_private_text(path, json.dumps(cp, ensure_ascii=False))
    acted(env, pid, request, "ask_butler")
    return reply(
        True,
        "已登记转交管家，这一轮结束后 Bridge 会连同用户本轮原话、引用、合并转发和附件一并交给管家，"
        "管家办完会把回执发回这里（首期不做自动交回）。回复里说一句已转给管家即可。",
        ask=parsed["ask"], replaced=replaced,
    )


def _ts_of(value) -> float:
    from covey.core.state import epoch_seconds

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(epoch_seconds(value) or 0.0)


def _goal_change_authorized(env, state: Path, record: dict, request, locked_at: float) -> bool:
    """Whether updating an already-written ``lead_goal`` in a later turn is backed by a newer owner message or owner answer."""
    from covey.core import board_read
    from covey.core.jobs import find_job_record
    from covey.core.state import read_json

    job = find_job_record(state, str(request.job_key or "")) or {}
    msg_id = str(job.get("message_id") or "")
    job_at = _ts_of((job.get("timings") or {}).get("received")) or _ts_of(job.get("created_at")) or float(board_read.ended_at(job) or 0.0)
    if (project_lead.owner_message(job) or msg_id.startswith("main-")) and (job_at >= locked_at or locked_at <= 0):
        return True
    ev_raw = str(request.args.get("evidence") or "").strip()
    if not ev_raw:
        return False
    project_topics = {str(record.get("lead_topic_id") or ""), *(t for t in record.get("threads") or () if isinstance(t, str))}
    for token in (part.strip() for part in ev_raw.replace("，", ",").replace("；", ",").split(",") if part.strip()):
        if token.startswith("msg:"):
            mid = token[4:].strip()
            found = find_job_record(state, mid) or {}
            found_at = float(board_read.ended_at(found) or 0.0) or _ts_of(found.get("created_at"))
            if (found.get("topic_id") in project_topics and project_lead.owner_message(found)
                    and found_at > locked_at):
                return True
        elif token.startswith("ask:"):
            qtok = token[4:].strip()
            qpath = state / "questions" / f"{qtok}.json"
            qrec = read_json(qpath, {}) if qpath.is_file() else {}
            if not isinstance(qrec, dict):
                qrec = {}
            ans_at = _ts_of(qrec.get("answered_at")) or _ts_of(qrec.get("updated_at")) or _ts_of(qrec.get("created_at"))
            by_party = (qrec.get("answer_by") or {}).get("party") if isinstance(qrec.get("answer_by"), dict) else ""
            if (qrec.get("topic_id") in project_topics and qrec.get("status") == "answered"
                    and by_party in ("", "owner") and triage.state(qrec) != triage.ANSWERED and ans_at > locked_at):
                return True
    return False


def project_goal(env, request):
    """The project's goal as the lead keeps it: the record's ``lead_goal`` {text, at, job}. The record's ``goal`` stays what
    the project was opened with (the owner's words, or the work it took over), which reads as no goal. Once written in an
    earlier turn, changing ``lead_goal`` requires a newer owner turn or explicit ``evidence`` (msg:<id> or ask:<token>).
    With 协作 on also its background, ``lead_background`` {text, at, job} (``background``): one of the two at least."""
    pid, record = lead(env, request)
    background = " ".join(str(request.args.get("background") or "").split())[:project_actions.BACKGROUND]
    if background and not turn_source.enabled():
        raise ValueError(BRIEF_OFF)
    if turn_source.enabled() and not background and not str(request.args.get("text") or "").strip():
        raise ValueError("text（目标）和 background（背景）至少给一个")
    text = text_of(request.args, limit=project_lead.TEXT, strict=True) if not background or str(request.args.get("text") or "").strip() else ""
    tone = reply_check.tone_fix((text, background), check_pressure=False)
    if tone:
        return reply(False, f"没有记下专项目标或背景：{tone}改好再调一次。", refused="tone")
    state = Path(env.state_dir)
    job_key = str(request.job_key or "")
    existing = record.get("lead_goal") if isinstance(record.get("lead_goal"), dict) else None
    if text and existing and str(existing.get("text") or "").strip():
        prev_text = str(existing.get("text") or "").strip()
        if prev_text != text and str(existing.get("job") or "") != job_key:
            locked_at = float(existing.get("at") or 0.0)
            if not _goal_change_authorized(env, state, record, request, locked_at):
                return reply(
                    False,
                    "专项的目标已锁定，不能在没有用户新要求的情况下自行修改或扩大范围。"
                    "若用户已在消息或问题卡中改了要求，请填 evidence（msg:<消息 id> 或 ask:<问题 token>）；"
                    "若推进中长出了独立的另一件事，请先用 project_ask 问用户，或通过 project_ask_butler 请管家新开专项。",
                )
    stamp = {"at": time.time(), "job": job_key}

    def change(data):
        if text:
            prev = data.get("lead_goal")
            if isinstance(prev, dict) and prev.get("text") and str(prev.get("text") or "").strip() != text:
                hist = list(data.get("goal_history") or ())
                hist.append(dict(prev))
                data["goal_history"] = hist[-20:]
            data["lead_goal"] = {"text": text, **stamp}
        if background:
            data["lead_background"] = {"text": background, **stamp}
    projects.update(env.state_dir, pid, change)
    acted(env, pid, request, "goal")
    return reply(True, "；".join(([f"已记下专项的目标：{text}"] if text else []) + ([f"已记下专项的背景：{background}"] if background else [])))


def snapshot_refused() -> str:
    """Where a state of the moment goes instead of the memory: the brief with 协作 on, else the card's notes."""
    return SNAPSHOT_REFUSED + (BRIEF_PLACE if turn_source.enabled() else NOTE_PLACE)


def project_remember(env, request):
    pid, record = lead(env, request)
    kind = request.args.get("kind")
    if kind not in NEW_KINDS:
        raise ValueError(REMEMBER_KINDS)
    text = text_of(request.args, limit=project_lead.TEXT, strict=True)
    state = Path(env.state_dir)
    legacy = "constraint" if kind == "rule" else "fact"
    if any(row["kind"] == legacy and row["text"] == text for row in project_memory.tombstones(state, record)):
        raise ValueError("用户删掉过这条专项记忆，不再记回去。")
    if SNAPSHOT.search(text):
        raise ValueError(snapshot_refused())
    tone = reply_check.tone_fix((request.args.get("title"), text), check_pressure=False)
    if tone:
        return reply(False, f"没有记进专项记忆：{tone}改好再调一次。", refused="tone")
    result = remember_new(state, pid, kind, text, request)
    if result["data"]["new"]:
        acted(env, pid, request, "memory")
    return result


def lead_room(state, pid) -> tuple[int, int]:
    """(rules, zi_count) of the lead's rules in force in the project (负责人记的: not the owner's)."""
    rules = [entry for entry in memstore.entries(state, scope="project", owner_key=pid, kinds=("rule",)) if entry.said != "owner"]
    return len(rules), sum(zi_count(entry.text) for entry in rules)


def room_refusal(state, pid, text) -> str:
    """Why the lead's new rule ``text`` does not fit the project's room for its rules (core/memory_review.py RULE_CAPS, the
    turn lists the titles alone past it), '' when it fits or says what a rule there says already."""
    from covey.core.memory_review import RULE_CAPS

    most, chars = RULE_CAPS["project"]
    if any(memstore.same_key(entry.text) == memstore.same_key(text)
           for entry in memstore.entries(state, scope="project", owner_key=pid, kinds=("rule",))):
        return ""
    count, used = lead_room(state, pid)
    if count < most and used + zi_count(text) <= chars:
        return ""
    return (f"负责人记的规矩已占满这个专项的名额（{most} 条 / {chars:,} 字，现在 {count} 条 {used:,} 字），没有记。"
            "先用 project_memory_revise 把说同一件事的合并（supersede，by 写要留的那条），或把不用每轮照做的改成资料"
            "（update，kind 写 fact），再记这条。")


def remember_new(state, pid, kind, text, request):
    """project_remember of a rule or a note through core/memory_gate.py write: the lead's (负责人记的), in force in the project
    at once; it goes to no 待审核 (the owner does not review the lead's lines one by one). A rule past the room for the lead's
    rules is refused (``room_refusal``), as are the gate's refusals (a state of the moment: the brief's). A new rule is a line
    on the lead's card (the job's ``lead_notes``). ValueError for what is refused (a title too long, memstore's)."""
    title = " ".join(str(request.args.get("title") or "").split())
    if zi_count(title) > limits.MEMORY_TITLE_CHARS:
        raise ValueError(f"title 最多 {limits.MEMORY_TITLE_CHARS} 个字，这次 {zi_count(title)} 个：写一句短的标题。")
    if kind == "rule":
        full = room_refusal(state, pid, text)
        if full:
            raise ValueError(full)
    written = memory_gate.write(state, kind=kind, scope="project", owner_key=pid, text=text, title=title, proof=None, by="lead",
                                source="project_remember", place="lead", origin={"job": str(request.job_key or "")}, strict=True)
    if written.entry is None:
        offered = f"可以改成：{written.rewrite}。" if written.rewrite else ""
        raise ValueError(f"{written.reason or '这条写法不合适'}，没有记。{offered}进度、分工、排期这类会变的现状不进记忆："
                         + (BRIEF_PLACE if turn_source.enabled() else NOTE_PLACE))
    entry = written.entry
    words = "规矩" if kind == "rule" else "资料"
    if written.done == memstore.SAME:
        return reply(True, f"专项记忆里已有这条「{entry.title}」，没有重复记。", id=entry.code, ref=entry.ref, new=False)
    if kind == "rule":
        card_line(state, request, entry)
    return reply(True, f"已记进专项{words}「{entry.title}」：{entry.text}。", id=entry.code, ref=entry.ref, new=True)


def card_line(state, request, entry) -> None:
    """负责人记下了：<the rule> · 管这个专项, with 不对, on the lead's card of this turn: a note in the job's ``lead_notes`` that
    app/memory/memory_collect.py shows with the turn's other memory lines once it ends. Never raises."""
    try:
        job = find_job_record(state, str(request.job_key or "")) or {}
        if not job.get("key"):
            return
        notes = [dict(note) for note in job.get("lead_notes") or () if isinstance(note, dict)]
        notes.append({"kind": "remembered", "by": "lead", "text": entry.text, "title": entry.title, "scope": "管这个专项",
                      "entry_id": memstore.parse_ref(entry.ref)[2], "ref": entry.ref, **({"code": entry.code} if entry.code else {})})
        upsert_job_record(state, str(job["key"]), lead_notes=notes[-5:])
    except Exception:  # noqa: BLE001 - the rule is written whether or not the card says so
        pass


def revise_refusal(action, entry, other=None) -> str:
    """Why the lead may not ``action`` (update, supersede or retire) the line ``entry`` (a row with its meta), '' when it may. The
    owner's 规矩 and his explicit limits are his alone; his 决定 (an answer he gave) keeps its words, is put away when it
    is done, and is replaced only by a later line of the owner's (``other``, what takes its place); the lead's own are the lead's."""
    facts = memory.describe(entry)
    if facts["asserted_by"] != turn_source.PARTY_OWNER:
        return ""
    if facts["layer"] == memory.RULE or entry["kind"] == "constraint":
        return "这是用户定的规矩（或他明确留下的限制），负责人不能改、替代或作废；要改请问用户，由用户自己在专项卡上改。"
    if action == "retire":
        return ""
    if action == "update":
        return "这是用户的决定，不能改正文；办完了用 retire 收进历史，用户有了新的答复就用 supersede（by 写那条新答复的 id）。"
    newer = other is not None and memory.describe(other)["asserted_by"] == turn_source.PARTY_OWNER and other.get("at", 0) > entry.get("at", 0)
    return "" if newer else "这是用户的决定，只能被用户更新的答复替代：by 写那条新答复的 id；负责人自己写的新条不行，请问用户。"


def memory_key(state, pid, given) -> tuple:
    """(the line's id in the project's memory.json, the entry when it lives in decisions.jsonl) of what the lead named: an id,
    a short code (core/memstore.py CODE_RE) or a ref; ValueError for one of another project or of no entry."""
    given = str(given or "").strip().strip("〔〕[]【】 ")
    if not given or any(row["id"] == given for row in project_memory.stored(state, pid)):
        return given, None  # A line's own id first: an old six-hex id can read like a short code (d55bfa).
    if not (memstore.is_code(given.upper()) or ":" in given):
        entry = memstore.find(state, f"decision:{pid}:{given}")  # A decision of decisions.jsonl, by the id its pack line shows.
        return (given, entry) if entry is not None and entry.ref.startswith("decision:") else (given, None)
    entry = memstore.find(state, given)
    if entry is None:
        raise ValueError(f"{given} 不在这个专项的记忆里（写专项记忆那一条末尾 [] 里的短码或 id）")
    if entry.scope != "project" or entry.owner_key != pid:
        raise ValueError(f"{given} 不是这个专项的记忆，负责人只能改本专项的")
    entry_id = entry.ref.rsplit(":", 1)[-1]
    if entry.ref.startswith("decision:") and not any(row["id"] == entry_id for row in project_memory.stored(state, pid)):
        return entry_id, entry
    return entry_id, None


def revise_decision(state, action, entry, args, origin):
    """project_memory_revise of a decision of decisions.jsonl: the owner's keeps its words and goes only when it is done
    (retire) or an answer of his newer than it takes its place (supersede ``by``); the lead's own as the lead likes."""
    mine = entry.said != "owner"
    because = {"job": origin.get("job", "")}
    if action == "update":
        if not mine:
            raise ValueError("这是用户的决定，不能改正文；办完了用 retire 收进历史，用户有了新的答复就用 supersede（by 写那条新答复的短码）。")
        text = " ".join(str(args.get("text") or "").split())
        if text and zi_count(text) > memstore.DECISION_CHARS:
            raise ValueError(overlong("text", text, memstore.DECISION_CHARS))
        made = memstore.edit(state, entry.ref, text=text or None, who="lead", because=because)
        return reply(True, f"已改专项记忆：{made.text}。", id=made.code)
    if action == "retire":
        made = memstore.settle(state, entry.ref, who="lead", because=because)
        return reply(True, f"已把这条专项记忆收进历史，不再每轮带上，仍可查：{made.text}", id=made.code)
    other = memstore.find(state, str(args.get("by") or "").strip()) if args.get("by") else None
    if other is None or other.ref == entry.ref or other.owner_key != entry.owner_key:
        raise ValueError("决定只能被同一专项里已有的一条替代：by 写那一条的短码" + ("" if mine else "，而且要是用户更新的答复"))
    if not mine and (other.said != "owner" or other.at <= entry.at):
        raise ValueError("这是用户的决定，只能被用户更新的答复替代：by 写那条新答复的短码；负责人自己写的新条不行，请问用户。")
    old = memstore.supersede(state, entry.ref, other.ref, who="lead", because=because)
    return reply(True, f"已用「{other.title}」替代「{old.title}」；旧的收进历史，不再每轮带上，仍可查。", id=other.code,
                 old=old.code, new=False)


def project_memory_revise(env, request):
    """Update, replace or put away a line of the project's memory (core/project_memory.py update, supersede, retire), named by
    its id or short code; a decision of decisions.jsonl through core/memstore.py (``revise_decision``)."""
    pid, _ = lead(env, request)
    args = request.args
    action, entry_id = str(args.get("op") or ""), str(args.get("id") or "").strip()
    if action not in REVISE_ACTIONS:
        raise ValueError("op 要是 " + "、".join(REVISE_ACTIONS) + " 之一")
    if not entry_id:
        raise ValueError("id 不能为空：写专项记忆那一条末尾 [] 里的短码或 id")
    kind, why = args.get("kind"), " ".join(str(args.get("why") or "").split())
    if kind and kind not in MEMORY_KINDS:
        raise ValueError("kind 要是 " + "、".join(OFFERED_KINDS) + " 之一")
    kind = ("constraint" if kind == "rule" else "fact") if kind in NEW_KINDS else kind
    text = " ".join(str(args.get("text") or "").split())
    if text and SNAPSHOT.search(text):
        raise ValueError(snapshot_refused())
    if text:
        tone = reply_check.tone_fix((text,), check_pressure=False)
        if tone:
            return reply(False, f"没有改专项记忆：{tone}改好再调一次。", refused="tone")
    common = {"why": why, "origin": {"job": str(request.job_key or "")}, "allow": revise_refusal}
    state = Path(env.state_dir)
    entry_id, decision = memory_key(state, pid, entry_id)
    if decision is not None:
        result = revise_decision(state, action, decision, args, common["origin"])
        acted(env, pid, request, "memory")
        return result
    if text and zi_count(text) > project_lead.TEXT:
        raise ValueError(overlong("text", text, project_lead.TEXT))
    by = str(args.get("by") or "").strip()
    if by:
        by = memory_key(state, pid, by)[0]
    ref, because = f"project:{pid}:{entry_id}", {"job": common["origin"]["job"]}
    was = memstore.find(state, ref)
    try:
        if action == "update":
            row = project_memory.update(state, pid, entry_id, text=text, kind=kind or "", **common)
            memstore.noted(state, was, ref, who="lead", action="edit", because=because)
            acted(env, pid, request, "memory")
            return reply(True, f"已改专项记忆：{row['text']}。改之前的原文留在修改记录里。", id=row["id"])
        if action == "supersede":
            old, new, made = project_memory.supersede(state, pid, entry_id, text=text, kind=kind or "",
                                                      by=by, **common)
            token = "u-" + secrets.token_hex(6)  # The new line and the old one put away are one step: one 撤销 takes both back.
            if made:
                memstore.noted(state, None, f"project:{pid}:{new['id']}", who="lead", action="add", because=because, token=token)
            memstore.noted(state, was, ref, who="lead", action="supersede", because=because, token=token)
            acted(env, pid, request, "memory")
            return reply(True, f"已用{'新写的' if made else '已有的'}一条替代原来那条：{new['text']}；"
                         "旧的收进历史，不再每轮带上，仍可查。", id=new["id"], old=old["id"], new=made)
        row = project_memory.retire(state, pid, entry_id, **common)
        memstore.noted(state, was, ref, who="lead", action="settle" if was is not None and was.kind == "decision" else "archive",
                       because=because)
        acted(env, pid, request, "memory")
        return reply(True, f"已把这条专项记忆收进历史，不再每轮带上，仍可查：{row['text']}", id=row["id"])
    except KeyError:
        raise ValueError("专项记录不在了") from None


def project_style(env, request):
    pid, record = lead(env, request)
    changes = {name: request.args[name] for name in project_lead.STYLE_CHOICES if name in request.args}
    for name, value in changes.items():
        if value not in project_lead.STYLE_CHOICES[name]:
            raise ValueError(f"{name} 要是 " + "、".join(project_lead.STYLE_CHOICES[name]) + " 之一")
    now = {**project_lead.style_of(record), **changes}
    if not changes:
        return reply(True, "现在的风格：" + "；".join(f"{name}={value}" for name, value in now.items()), style=now)
    text = "汇报风格：" + "；".join(f"{name}={value}" for name, value in now.items())
    # One style line in the memory (the last word the owner gave), written with the record's style field.
    project_memory.set_style(env.state_dir, pid, text, also=lambda data: data.__setitem__("style", now))
    project_lead.keep_style(env.state_dir, now)  # The next project starts from it.
    acted(env, pid, request, "style")
    return reply(True, "已改风格：" + "；".join(f"{name}={value}" for name, value in now.items()), style=now)


def project_finish(env, request):
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "再收尾"))
    gate = finish_gate(record)
    if gate:
        return reply(False, gate, gate="owner_first")
    # The finish note keeps the summary's lines, as project_note's does; the record's state_reason (the 专项卡's line, the
    # reopened summary) and this reply have it on one line.
    written = text_of(request.args, "summary", limit=project_lead.NOTE_TEXT, strict=True, lines=True)
    bad, fix = _bad_tone_words((written,), check_pressure=False), report_fix(written)
    if bad or fix:
        said = f"正文带有禁用的旧称呼或黑话（{'、'.join(bad)}），请改成平实的日常中文。" if bad else ""
        return reply(False, f"没有收尾：{said}{fix}改好再调一次。", refused="tone")
    summary = " ".join(written.split())
    live = project_lead.live_members(env.state_dir, record)
    if live:
        return reply(False, f"还有话题在做或等用户（{'、'.join(live)}），不能收尾：等它们结束，或先处理掉。", live=live)
    unmet, items, gaps = checklist_gate(env.state_dir, record)
    if unmet:
        return reply(False, unmet, gate="checklist", unmet=items, gaps=gaps)
    item = project_lead.entry(written, limit=None, lines=True, report=True, kind="finish", job=request.job_key)

    def change(data):
        data["state_job"] = request.job_key
        rows = data.get("notes")
        rows = data["notes"] = rows if isinstance(rows, list) else []
        rows.append(item)
        del rows[:-project_lead.NOTES_KEPT]
    # The end puts away what the lead asked the owner and he has not answered, this turn's ask too (app/project/project_end.py).
    _, retired = project_end.end(env.state_dir, pid, projects.DONE, summary, also=change, topics=getattr(env, "topics", None),
                                 spare=request.job_key, log=getattr(getattr(env, "runtime", None), "log", None))
    dropped = [entry for entry in checklist.items(record) if entry["state"] == checklist.DROPPED] \
        if turn_source.enabled() else []
    told = ("；目标检查表里用户说不做的：" + "；".join(f"{entry['id']}「{cut(entry['criterion'], 40)}」（{cut(entry['gap'], 40)}）"
                                              for entry in dropped) + "，汇报里写明") if dropped else ""
    closed = f"；你问用户还没答的 {len(retired)} 张问题卡已收起" if retired else ""
    return reply(True, f"专项已记为完成：{summary}{told}{closed}", state=projects.DONE)


def member_ref(env, record, ref, where) -> str:
    """The topic id of ``ref`` (T number or topic id) when it is one of the project's topics; ValueError, with ``where`` (the row it is
    in) when it is not or there is none."""
    found = butler_topics.find_topic(env, env.chat(), ref)
    if isinstance(found, str):
        raise ValueError(f"{where}：{found}")
    if found[1].topic_id not in (record.get("threads") or ()):
        label = topic_label(Path(env.state_dir), found[1].topic_id) or found[1].topic_id[:8]
        raise ValueError(f"{label} 不是这个专项的话题：先用 project_topic_send 把它收进来，或换成专项里交付这一条的话题。")
    return found[1].topic_id


def topic_rows(env, record, rows, what) -> list:
    """``rows`` (items or actions of the call) with the topics they name (``topic`` of an item, ``topics`` of an item or an action) as
    topic ids of the project's; ValueError for one that is not (``member_ref``)."""
    out = []
    for row in rows:
        row = dict(row) if isinstance(row, dict) else row
        if isinstance(row, dict):
            where = row.get("id") or what
            if str(row.get("topic") or "").strip():
                row["topic"] = member_ref(env, record, row["topic"], where)
            if row.get("topics") is not None:
                refs = row["topics"] if isinstance(row["topics"], list) else [row["topics"]]
                row["topics"] = [member_ref(env, record, ref, where) for ref in refs if str(ref or "").strip()]
        out.append(row)
    return out


OWNER_ANSWERED = ("submitting", "answered", "uncertain")  # A question the owner gave his answer to (its delivery aside).


def owner_basis(env, record, ref) -> bool:
    """Whether ``ref`` (core/project_checklist.py BASIS: msg:<id> or ask:<token>) is the owner's own word in ``record``'s
    project: his message in it (app/project/triage.py owner_message, project_answer's msg: ground), a question of the project's
    topics (the lead's or a member's) he answered himself (its ``answer_by`` party owner, WAVE12 C2), or his 收尾 on the
    project's pause card (core/project_checklist.py pause_ref). Reads only."""
    kind, _, key = ref.partition(":")
    if kind == "msg":
        return bool(triage_flow.owner_message(env, record, key))
    if ref.startswith(checklist.PAUSE_REF):
        ask = record.get("pause_ask") if isinstance(record.get("pause_ask"), dict) else {}
        return ask.get("choice") == "finish" and checklist.pause_ref(ask) == ref
    if not triage_flow.MESSAGE_ID.fullmatch(key):
        return False
    question = read_object(triage_flow.question_path(env.state_dir, key))
    topics = {str(record.get("lead_topic_id") or ""), *(topic for topic in record.get("threads") or () if isinstance(topic, str))}
    by = question.get("answer_by") if isinstance(question.get("answer_by"), dict) else {}
    return (question.get("token") == key and question.get("topic_id") in topics and question.get("chat_id") == record.get("chat_id")
            and question.get("status") in OWNER_ANSWERED and by.get("party") == turn_source.PARTY_OWNER)


def dropped_bases(env, record, rows) -> tuple:
    """(the refs that are the owner's word, ``owner_basis``; those that are not) among what the rows of a project_checklist
    call that turn an item ``dropped`` name in their ``evidence`` (an item's own evidence when the row gives none), each
    once. core/project_checklist.py apply then takes a drop only on one of the first (W2-C)."""
    by_id = {item["id"]: item for item in checklist.items(record)}
    refs = []
    for row in rows:
        if isinstance(row, dict) and row.get("state") == checklist.DROPPED:
            text = row.get("evidence") if "evidence" in row else by_id.get(str(row.get("id") or ""), {}).get("evidence")
            refs.extend(checklist.bases_of(text))
    good, bad = set(), []
    for ref in dict.fromkeys(refs):
        (good.add(ref) if owner_basis(env, record, ref) else bad.append(ref))
    return good, bad


# An item that turned the owner's in this call (core/project_checklist.py waiting_since): the 看板, 手上的事, 早晚汇总 and the web
# page count 要你处理 from one ledger of cards (docs/ui.md U12), which an item of the checklist is not in. Unasked, the owner
# never sees it and the project stands still (T961: one waited 41 hours with no topic running, T971).
OWNER_ASK = ("{ids} 的下一步在用户手上，但看板、飞书和网页的“要你处理”只数问题卡：这一轮就用 project_ask 问他，"
             "说清要他做的那一件事（能在卡上答就让他在卡上答），不然他看不到、专项会一直停在这里。")


# A short title past core/project_checklist.py SHORT is taken (cut to what the record keeps): refused, a lead would be turned
# back over its length again and again; told, it cuts it the next time (T1003: the owner's 14 字).
LONG_TITLE = (f"{{ids}} 的短标题超过 {checklist.SHORT} 字，先收下了；下次改检查表时缩到 {checklist.SHORT} 字以内"
              "（网页上就用它叫这一条，太长会被截断）。")


def project_checklist(env, request):
    """The project's 目标检查表 (core/project_checklist.py, 协作 on): items added or changed (``items``; a ``topic`` or ``topics`` are
    this project's topics, T number or topic id), 协作 gaps closed (``close_gaps``), the 简报's actions added or changed
    (``actions``, core/project_actions.py), or nothing given to read them. The record changes under its lock, items first and
    then actions, which may name the items just written (each ``apply`` checks everything first: a refusal writes nothing, of
    either). The answer is the checklist as the pack shows it, and, for ``actions`` or a read, the 简报 above it."""
    pid, record = lead(env, request)
    if not turn_source.enabled():
        return reply(False, CHECKLIST_OFF)
    state = Path(env.state_dir)
    args = request.args
    rows, close, acts = (args.get(key) if isinstance(args.get(key), list) else [] for key in ("items", "close_gaps", "actions"))
    what = ("目标检查表和简报" if rows or close else "简报") if acts else "目标检查表"
    if rows or close or acts:
        active(record, "改目标检查表")
        check_texts = []
        for row in rows:
            if isinstance(row, dict):
                check_texts.extend((row.get("title"), row.get("criterion"), row.get("gap")))
        for act in acts:
            if isinstance(act, dict):
                check_texts.extend((act.get("title"), act.get("note")))
        tone = reply_check.tone_fix(check_texts, check_pressure=False)
        if tone:
            return reply(False, f"{what}没有改：{tone}改好再调一次。", refused="tone")
        try:
            wanted, wanted_actions = topic_rows(env, record, rows, "新条目"), topic_rows(env, record, acts, "新动作")
        except ValueError as exc:
            return reply(False, str(exc))
        receipts, changed = project_lead.inbox_items(state, pid), []
        bases, unproven = dropped_bases(env, record, wanted)  # Read before the record's lock: nothing of it under the lock.

        def change(data):
            if rows or close:
                changed[:] = checklist.apply(data, wanted, close, receipts=receipts, job=request.job_key, bases=bases,
                                             titled=True)
            if acts:
                changed.extend(project_actions.apply(data, wanted_actions, job=request.job_key))
        try:
            record = projects.update(state, pid, change)
        except ValueError as exc:
            told = (f"；这些依据 Bridge 核对不上（不是用户在这个专项里说的话或他本人答过的题）：{'、'.join(unproven)}"
                    if unproven else "")
            return reply(False, f"{what}没有改：{exc}{told}")
        if changed:
            acted(env, pid, request, "checklist")
    else:
        changed = []
    members = project_lead.member_rows(state, record)
    if rows or close or acts:
        text = project_lead.checklist_block(state, record, members, detail=True,
                                            met_limit=project_lead.MET_CHECKLIST_SHOWN, keep_ids=set(changed))
    else:
        met_count = sum(1 for item in checklist.items(record) if item["state"] in checklist.MET)
        text = project_lead.checklist_block(state, record, members, detail=True, compact_met=met_count > 30)
    if acts or not (rows or close):
        text = project_lead.brief_block(state, record, members, full=True, detail=True) + "\n" + text
    head = f"已更新{what}（{'、'.join(changed)}）。" if changed else ""
    stamp = (record.get(checklist.FIELD) or {}).get("at") if isinstance(record.get(checklist.FIELD), dict) else None
    turned = [item["id"] for item in checklist.items(record)
              if item["id"] in changed and item["waiting_since"] and item["waiting_since"] == stamp]
    if turned:
        head += OWNER_ASK.format(ids="、".join(turned))
    long = checklist.long_titles(checklist.items(record), changed)
    if long:
        head += LONG_TITLE.format(ids="、".join(long))
    left, gaps = checklist.unmet(record, project_lead.inbox_items(state, pid))
    return reply(True, head + "\n" + text if head else text, unmet=[item["id"] for item in left], gaps=[gap["id"] for gap in gaps])


def held_topic(env, request, record):
    """(app, context, chat) of the member topic ``thread`` names; ValueError saying why not."""
    chat = env.chat()
    found = butler_topics.find_topic(env, chat, request.args.get("thread"))
    if isinstance(found, str):
        raise ValueError(found)
    app, ctx, _ = found
    if ctx.topic_id not in (record.get("threads") or ()):
        raise ValueError(f"{topic_label(Path(env.state_dir), ctx.topic_id) or ctx.topic_id[:8]} 不是这个专项的话题。")
    return app, ctx, chat


def project_answer(env, request):
    """Answer the member topic's held choice question for the owner (app/project/triage.py answer). Its grounds (``evidence``) are
    checked first, with 协作 (COVEY_COLLAB) on or off (W0-2: off, the lead had answered on nothing): none of the owner's that
    still holds (app/project/triage.py grounds), and nothing is answered (the question stays held; the refusal says to escalate)."""
    pid, record = lead(env, request)
    if not triage.enabled():
        return reply(False, TRIAGE_OFF)
    active(record, "替用户答题")
    try:
        app, ctx, chat = held_topic(env, request, record)
    except ValueError as exc:
        return reply(False, str(exc))
    try:
        found = triage_flow.grounds(env, record, request.args.get("evidence"), asked=triage_flow.held_words(env, ctx.topic_id))
    except ValueError as exc:
        return reply(False, f"没有替用户答：{exc}", refused="evidence")
    try:
        done = triage_flow.answer(env, app, ctx, chat, record, request.args.get("answers"), f"lead-{request.id}", found)
    except ValueError as exc:
        return reply(False, str(exc))
    acted(env, pid, request, "answer")
    if done["status"] == "uncertain":
        return reply(False, f"{done['label']} 的回答已保存，但送达状态未确认：先用 topic_read 核对，别再答一次。", status="uncertain")
    if done["status"] == "pending":
        return reply(True, f"已把回答交给 {done['label']} 的任务进程：{done['line']}。它还没确认收到；"
                     f"{triage.ANSWERING} 秒内没送到，问题会转给用户（专项卡的分流记录会写）。先别再答一次。", status="pending")
    return reply(True, f"已替用户答了 {done['line']}（话题照常往下做，记在专项卡的分流记录里，用户不同意会在那个话题里直接说）。",
                 status=done["status"])


def project_escalate(env, request):
    """Hand the member topic's held question to the owner now, with ``why`` on the card (app/project/triage.py escalate)."""
    pid, record = lead(env, request)
    if not triage.enabled():
        return reply(False, TRIAGE_OFF)
    why = text_of(request.args, "why", limit=120)
    # Optional, for the card the owner reads on a phone (cards/question_cards.py ``lead_notes``); absent: the card as before.
    extra = {key: " ".join(str(request.args.get(key) or "").split())[:limit]
             for key, limit in (("context", 120), ("recommend", 100), ("if_not", 120))}
    extra = {key: value for key, value in extra.items() if value}
    try:
        app, ctx, chat = held_topic(env, request, record)
    except ValueError as exc:
        return reply(False, str(exc))
    rows = triage_flow.held_questions(env.state_dir, {ctx.topic_id})
    if not rows:
        return reply(False, "这个话题现在没有交给你的问题（可能已经转给用户，或超过 1 分钟了）。")
    sent = [triage_flow.escalate(env, row, why, by="lead", **extra) for _, row in rows]
    acted(env, pid, request, "escalate")
    label = topic_label(Path(env.state_dir), ctx.topic_id) or ctx.topic_id[:8]
    return reply(True, f"已转给用户：{label} 的问题卡" + ("已发出。" if all(sent) else "还没发出去，系统会请用户重新投递。"), sent=all(sent))


def project_lane(env, request):
    from covey.app.butler.butler_projects import project_lane as _project_lane
    return _project_lane(env, request)


TOOLS = {"project_topic_start": project_topic_start, "project_topic_send": project_topic_send,
         "project_topic_fork": project_topic_fork, "project_topic_stop": project_topic_stop,
         "project_note": project_note, "project_ask": project_ask, "project_ask_close": project_ask_close,
         "project_ask_butler": project_ask_butler,
         "project_goal": project_goal, "project_remember": project_remember,
         "project_memory_revise": project_memory_revise, "project_style": project_style,
         "project_finish": project_finish, "project_answer": project_answer, "project_escalate": project_escalate,
         "project_checklist": project_checklist, "project_lane": project_lane}


# 话题优先 (COVEY_TOPIC_FIRST=1, core/topic_first.py): a lead that finds one line only hands its project back as an ordinary topic.
DOWNGRADE_MAX = 1  # Topics a project may have (its threads and the one it grew from) when its lead downgrades it.
DOWNGRADE_WHY = 200
DOWNGRADE_OFF = "话题优先没有开（COVEY_TOPIC_FIRST）：负责人不能自己把专项降为普通话题；要降，请用户在专项卡上点「不要专项」。"
DOWNGRADE_NO_CARD = "专项卡还没发出来，Bridge 找不到这个专项的负责人话题，没有降：先照常推进，或请用户在专项卡上点「不要专项」。"


def project_downgrade(env, request):
    """话题优先 (COVEY_TOPIC_FIRST=1, core/butler_tool_specs.py DOWNGRADE_TOOL): the lead found the work one line, so its project
    becomes an ordinary topic again the way the owner's 不要专项 on its card makes it one (app/project/project_clicks.py ``downgrade``):
    cancelled with the reason ``downgraded``, its topic an ordinary one, the card one line, the card's message back to that
    topic, and the lead's other queued or running tasks stopped, never the turn that calls it, which ends as it would. Only a
    project of at most DOWNGRADE_MAX topics (its threads and the one it grew from); one of more is refused, its topics named.
    A topic the lead handed on in a turn the owner was in relays its conclusions as an ordinary topic's (app/butler/relay_targets.py
    ``relay_target``: the same chain up to his message as ``awaited_target`` took). ``why`` is kept on the record
    (``downgrade_why``)."""
    from covey.app.project import lead_harness, project_clicks

    if not topic_first.enabled():
        return reply(False, DOWNGRADE_OFF)
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "降为普通话题"))
    why = text_of(request.args, "why", limit=DOWNGRADE_WHY)
    state = Path(env.state_dir)
    if not owner_there(state, request.job_key):
        return reply(False, DOWNGRADE_AWAY)
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    topics = [topic for topic in dict.fromkeys([origin.get("topic_id"), *(record.get("threads") or ())])
              if isinstance(topic, str) and topic]
    labels = [topic_label(state, topic) or topic[:8] for topic in topics]
    if len(topics) > DOWNGRADE_MAX:
        return reply(False, f"专项里有 {len(topics)} 个话题（{'、'.join(labels)}），不是只有一条线，不能降为普通话题："
                     "照常推进。", topics=labels)
    found = lead_harness.target(env.topics, state, record.get("lead_topic_id"), str(record.get("chat_id") or ""), pid)
    if found is None:
        return reply(False, DOWNGRADE_NO_CARD)
    app, ctx = found[0], found[1]
    said = project_clicks.downgrade(app.controls, ctx, record, spare=request.job_key)
    now = projects.read_record(state, pid) or {}
    if now.get("state") != projects.CANCELLED or now.get("state_reason") != projects.DOWNGRADED:
        return reply(False, said)
    projects.update(state, pid, lambda data: data.update(downgrade_why=why, downgrade_job=request.job_key))
    log = getattr(getattr(env, "runtime", None), "log", None)
    if log is not None:
        log(f"project downgraded by its lead project={pid[:8]} topics={len(topics)} job={request.job_key[-12:]}")
    if labels:
        nxt = (f"{labels[0]} 现在是普通话题，自己做完；你在用户在场的一轮里开它、给它加话的，它的结论照常直接发给用户。"
               f"回复里一句话告诉用户降了、{labels[0]} 接着做，然后结束这一轮。")
    else:
        nxt = "它没有话题，这件事还没交给任何话题：回复里告诉用户，请他对管家说一句由管家开普通话题，然后结束这一轮。"
    return reply(True, "专项已降为普通话题，专项卡缩成一行，之后不会再叫醒你。" + nxt, topics=labels, said=said)


TOOLS["project_downgrade"] = project_downgrade
# A wake-up turn the owner is not in (app/project/project_loop.py WAKE_TEXT): a downgrade there would leave its topic's conclusions
# nowhere he looks (no relay target), so the lead tells him instead, in a report no style keeps back.
DOWNGRADE_AWAY = ("叫醒你的这一轮用户不在场，没有降级：降了以后这个话题的结论没有地方发给用户。用 project_note（kind 写 milestone、"
                  "report 为 true）告诉用户这件事只有一条线、建议降为普通话题，用户点专项卡上的「不要专项」就降；或者等用户在场的那一轮再降。")


def owner_there(state_dir, job_key) -> bool:
    """Whether the lead's turn ``job_key`` is one the owner is in: his own (his message, the butler's project_send, the web
    page), the first turn of a project he opened (a wake-up carrying his message, app/project/project_loop.py started_by), or a
    wake-up he spoke into (``owner_present``). A record gone counts as not."""
    record = find_job_record(Path(state_dir), job_key) if job_key else None
    if not record:
        return False
    if not projects.wake_turn(record):
        return True
    return bool(record.get("owner_present")) or is_owner_direct_message_id(turn_source.origin(record).get("message_id"))
