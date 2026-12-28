"""The tools of a project's lead (docs/architecture.md 专项, core/butler_tool_specs.py PROJECT_TOOLS), handlers as
app/butler_env.py describes them; app/butler_tools.py puts them with the butler's. Only the job of a project's lead
(app/project_lead.py, COVEY_PROJECTS=1) may call them: ``lead`` finds the project from the job's topic and refuses any other.

- ``project_topic_start``, ``project_topic_send`` hand the work to the project's member topics through the butler's own
  functions (app/butler_topics.py topic_start, topic_send: a call from a lead's job opens or feeds a member topic, ``lead_of``).
  A project has no limit on the member topics working at once (deploys that would clash queue instead).
- ``project_topic_stop`` stops one member topic for the owner (its tasks, and the question it waits on, which is cancelled
  with the reason ``lead_stop``); the topic stays in the project's list and counts as ended.
- ``project_note`` (a line for the project's card; ``report`` marks what the owner is to hear, filtered by the style),
  ``project_goal`` (the goal and its done-when as the lead keeps them, ``lead_goal``: the web page shows it under the project's name),
  ``project_remember`` (the project's memory), ``project_style``, ``project_finish`` write the project's record
  (core/projects.py update, under its record lock; no Feishu call). ``project_finish`` refuses a project 整理专项 made that the
  owner has not spoken in and the lead has handed no work to (``finish_gate``).
- ``project_answer`` and ``project_escalate`` are phase 2's question triage (P2-5, COVEY_PROJECT_TRIAGE=1; they are listed
  to the lead only then, and answer that it is off otherwise): the lead answers a member topic's held choice question as the
  owner would (the question's own submit path, with a note that the lead answered) or hands it to the owner with a reason
  (app/triage.py). With 协作 on (COVEY_COLLAB=1), or when it names them, an answer stands on ``evidence`` the Bridge checks
  (app/triage.py grounds): no ground of the owner's that still holds, no answer.
- With 协作 on, ``project_checklist`` keeps the project's 目标检查表 (core/project_checklist.py), and ``project_finish``
  refuses while an item of it is not met or a 协作 gap is not dealt with (``checklist_gate``).

A tool that hands out, stops or answers (``acted``) marks the lead's turn as one that changed something, so the reply of
a wake-up turn that did is sent to the owner (app/project_loop.py reported: 有变化才发).

A refusal is a ValueError, which app/butler_tools.py ButlerTools.execute turns into an answer the lead reads."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import time
from pathlib import Path

from covey.app import binding, butler_handoff, butler_topics, project_end, project_lead, project_review, steward, triage as triage_flow
from covey.app import project_context
from covey.app.butler_env import reply
from covey.core import butler, memory, project_gates, project_memory, projects, topic_first, triage, turn_source
from covey.core import project_checklist as checklist
from covey.core import project_progress as progress
from covey.core import project_proposals as proposals
from covey.core.redaction import topic_redaction
from covey.core.butler_tool_specs import ASK_MAX
from covey.core.checkpoint import CARD_SUMMARY_CHARS, read_checkpoint
from covey.core.jobs import checkpoint_file, find_job_record
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_private_text
from covey.core.store import directory_store
from covey.core.text import ZI_RULE, cut, kept_lines, zi_count
from covey.core.topics import find_topic_by_number, topic_file, topic_label

KINDS = ("milestone", "thread", "note")
ASK_ORIGIN = "project_ask"
OVERLONG_ROWS = 5
MEMORY_KINDS = (*project_memory.KINDS[:-1], *project_memory.LEGACY_KINDS)  # style is project_style's; practice and pitfall are the older names of constraint.
OFFERED_KINDS = project_memory.KINDS[:-1]
SNAPSHOT = re.compile(r"现网第\s*\d+\s*代|第\s*\d+\s*代(?:部署|发版|发布|版本)|余量\s*[约≈]?\s*\d+\s*卡|剩余\s*\d+\s*卡|"
                      r"(?:当前|目前|现在)(?:进度|已完成|完成)\s*\d+\s*[%/]|进度\s*\d+\s*%")
SNAPSHOT_REFUSED = ("这是某一刻的快照（发版号、现网第几代、集群余量、当前进度这类），过后就过时，不要记进专项记忆：写 project_note"
                    "（专项卡上的进展），记忆里只放长期成立的决定、约束、联系人和事实。")
REVISE_ACTIONS = ("update", "supersede", "retire")
ACTED_KEPT = 40  # The record's ``acted`` rows kept: one a lead turn that handed out, stopped or answered.
TRIAGE_OFF = "问题分流没有开：负责人不能替主人答题，也不能转交问题；话题里的问题会直接问主人。"
CHECKLIST_OFF = "协作没有开（COVEY_COLLAB）：没有目标检查表，收尾照原来的规则。"
LONG_TITLE = (f"{{ids}} 的短标题超过 {checklist.SHORT} 字，先收下了；下次改检查表时缩到 {checklist.SHORT} 字以内"
              "（网页上就用它叫这一条，太长会被截断）。")
FINISH_NEXT = ("现在不能收尾。先安排补齐：project_topic_send 让原话题返工，或 project_topic_start 开新话题；核对过证据再用 project_checklist "
               "把那一条标 done（写 evidence）；主人说不要了的标 dropped，在 gap 里写主人怎么说的；协作缺口处理完用 close_gaps 写怎么处理的。"
               "要主人定范围或取舍的，用 project_ask 问他。")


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
DONE_NEXT = ("主人在专项里说一句话（负责人话题、专项的话题、管家转来、网页上）专项就会自动重开；"
             "告诉主人这一点和你打算怎么做，不要说做不了。")
OWNER_FIRST = ("这个专项是整理专项时把已有的话题收进来建的，建好后主人还没在里面说过话、你也还没派过活："
               "收进来的话题做完不等于专项完成，现在不能收尾。用 project_note（标 report）说清每个话题做到哪、还剩什么，"
               "然后结束这一轮，等主人下一步；主人在专项里说过话、或你派过活之后才能 project_finish。")


def ended_words(record, what) -> str:
    """Why a lead's tool refuses ``what`` in a project that is not active, and what comes next."""
    state = record.get("state")
    words = f"专项现在是{STATE_NAMES.get(state, state)}，不能{what}。"
    if state == projects.DONE:
        return words + DONE_NEXT
    if state == projects.PAUSED:
        return words + "主人在专项里说话或在停住卡上点继续，专项就会重新开始。"
    return words


def active(record, what="这件事") -> None:
    if record.get("state") != projects.ACTIVE:
        raise ValueError(ended_words(record, what))


def finish_gate(record) -> str:
    """'' when the lead may finish ``record``; else why not (``OWNER_FIRST``): a project 整理专项 made of topics that were there
    already (origin ``tidy``), which the owner has not spoken in since (``owner_at``, app/project_loop.py owner_spoke) and
    its lead has handed no work to (``acted``). Its topics all done is how it began, not its goal reached (else a
    project split off would be finished by its lead's first wake-up turn). A project the owner started (direct, an
    upgrade) began with his words."""
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    if origin.get("kind") != "tidy" or record.get("owner_at") or record.get("acted"):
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
    """``args[name]`` on one line, cut to ``limit``; ValueError when empty. ``strict``: one longer in ``zi_count`` is
    refused instead, naming its longest lines (``overlong``); ``lines``: its lines kept (``kept_lines``)."""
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
    rows = sorted(((zi_count(line), at, line) for at, line in enumerate(text.split("\n"), 1) if line.strip()),
                  key=lambda row: (-row[0], row[1]))[:OVERLONG_ROWS]
    longest = "；".join(f"第 {at} 行 {size} 字「{cut(line.strip(), 12)}」" for size, at, line in rows)
    size = zi_count(text)
    return (f"{name} 最多 {limit} 字（这次 {size} 字，至少要删 {size - limit} 字；{ZI_RULE}，换行不算）。最长的几行：{longest}。"
            "删掉或缩短这几行，其余照抄再调一次，不用整段重写；Bridge 不替你截断。")


def acted(env, pid, request, what) -> None:
    """Mark the lead's turn ``request.job_key`` as one that changed something the owner is to hear of (``what``: start,
    send, stop, answer, escalate), once a turn: app/project_loop.py ``reported`` sends a wake-up turn's reply then."""
    key = str(getattr(request, "job_key", "") or "")
    if not key:
        return

    def change(data):
        rows = data.get("acted")
        rows = data["acted"] = rows if isinstance(rows, list) else []
        if not any(isinstance(row, dict) and row.get("job") == key for row in rows):
            rows.append({"job": key, "what": what, "at": time.time()})
        del rows[:-ACTED_KEPT]
    projects.update(env.state_dir, pid, change)


def _topic_in_project(state: Path, pid: str, topic_id: str) -> bool:
    """Verify ``topic_id`` is currently a member of ``pid`` (both ``topic.json`` and ``project.threads`` agree)."""
    if not topic_id:
        return False
    found = projects.topic_project(state, str(topic_id))
    if found is None or found.role != projects.MEMBER or found.id != str(pid):
        return False
    rec = projects.read_record(state, pid)
    return bool(rec) and str(topic_id) in (rec.get("threads") or ())


def _resolve_lead_request_for_dispatch(state: Path, pid: str, request, topic_id: str | None) -> tuple[dict | None, str]:
    """Validate and resolve a taken ``lead_request`` BEFORE dispatching ``project_topic_send`` / ``project_topic_start``.
    Rejects ambiguous multi-request dispatches, unknown/mismatched ``request_id``, stale source/target membership, and
    already-dispatched / uncertain intents before any job is enqueued."""
    job_key = str(getattr(request, "job_key", "") or "")
    args = getattr(request, "args", None) or {}
    req_id = str(args.get("request_id") or "").strip()
    if not job_key:
        if req_id:
            return None, f"未派活：本轮未领取协调请求 {req_id}，请核对收件箱中的 leadreq- 编号后重试。"
        return None, ""
    all_reqs = [
        item for item in project_lead.taken_receipts(state, pid, job_key)
        if item.get("kind") == project_lead.LEAD_REQUEST_KIND and item.get("thread")
    ]
    if req_id:
        chosen = next((item for item in all_reqs if str(item.get("id") or "") == req_id), None)
        if chosen is None:
            return None, f"未派活：本轮未领取协调请求 {req_id}，请核对收件箱中的 leadreq- 编号后重试。"
        integrator = str(chosen.get("thread") or "")
        if not _topic_in_project(state, pid, integrator):
            return None, f"未派活：协调请求 {req_id} 的发起话题已不在当前专项内。"
        targets = [str(t) for t in (chosen.get("targets") or ()) if t]
        if any(not _topic_in_project(state, pid, t) for t in targets):
            return None, f"未派活：协调请求 {req_id} 涉及的目标话题归属已变更，请先核对专项成员。"
        if topic_id:
            if integrator == topic_id:
                return None, f"未派活：协调请求 {req_id} 的目标话题与发起话题相同。"
            if targets and topic_id not in targets:
                return None, f"未派活：协调请求 {req_id} 指定的目标不包含当前派活话题。"
            if not _topic_in_project(state, pid, topic_id):
                return None, "未派活：目标话题已不在当前专项内。"
        return chosen, ""

    if not all_reqs:
        return None, ""
    if topic_id:
        candidates = [
            item for item in all_reqs
            if str(item.get("thread") or "") != topic_id
            and (topic_id in (item.get("targets") or ()) or not item.get("targets"))
        ]
        if not candidates:
            return None, ""
        if len(candidates) > 1:
            ids = "、".join(str(item.get("id") or "?") for item in candidates)
            return None, f"未派活：本轮有多条涉及该目标的协调请求（{ids}）存在歧义，请补传 request_id 指定响应哪条请求后重试。"
        chosen = candidates[0]
        integrator = str(chosen.get("thread") or "")
        targets = [str(t) for t in (chosen.get("targets") or ()) if t]
        if not _topic_in_project(state, pid, integrator) or any(not _topic_in_project(state, pid, t) for t in targets):
            if topic_id in targets:
                return None, f"未派活：协调请求 {chosen.get('id')} 涉及的话题归属已变更，请先核对专项成员。"
            return None, ""
        return chosen, ""

    # Opening a brand-new topic without request_id: only untargeted requests can match.
    candidates = [item for item in all_reqs if not item.get("targets")]
    if len(candidates) > 1 and any(item.get("back") is True for item in candidates):
        ids = "、".join(str(item.get("id") or "?") for item in candidates)
        return None, f"未开新话题：本轮有多条未指定目标的协调请求（{ids}）存在歧义，请补传 request_id 指定响应哪条请求后重试。"
    if len(candidates) == 1:
        chosen = candidates[0]
        if not _topic_in_project(state, pid, str(chosen.get("thread") or "")):
            return None, ""
        return chosen, ""
    return None, ""


def link_lead_back(env, pid, request, topic_id, *, text, after=None, chosen=None) -> str:
    """交回 for a same-project ``lead_request`` with ``back=True`` (when 协作 is on): binds the member topic opened or
    dispatched by this lead turn back to the requesting member topic ONLY when unambiguously matched (preferring
    explicit ``request_id``, never filtering by ``back`` first or guessing across multiple requests to the same target),
    and re-verifies source/target membership in ``pid`` before binding."""
    feature = getattr(env, "collab", None)
    if feature is None or not topic_id or not getattr(request, "job_key", ""):
        return ""
    state = Path(env.state_dir)
    chat = env.chat()
    if chosen is None:
        all_reqs = [
            item for item in project_lead.taken_receipts(state, pid, str(request.job_key))
            if item.get("kind") == project_lead.LEAD_REQUEST_KIND and item.get("thread")
        ]
        if not all_reqs:
            return ""
        args = getattr(request, "args", None) or {}
        req_id = str(args.get("request_id") or "").strip()
        if req_id:
            chosen = next((item for item in all_reqs if str(item.get("id") or "") == req_id), None)
            if chosen is None:
                return f"未自动绑定交回：本轮未领取协调请求 {req_id}，请核对收件箱中的 leadreq- 编号"
            if chosen.get("back") is not True:
                return ""
            if str(chosen.get("thread") or "") == topic_id:
                return "未自动绑定交回：目标话题与发起话题相同"
            targets = list(chosen.get("targets") or ())
            if targets and topic_id not in targets:
                return f"未自动绑定交回：请求 {req_id} 指定的目标不包含当前派活话题"
        else:
            # Match against ALL taken lead_requests (including back=False) so a non-back request to the same target
            # never misattributes hand_back to an unrelated back=True request, and a targeted request never attaches
            # to an unrelated newly-started/other topic.
            candidates = [
                item for item in all_reqs
                if str(item.get("thread") or "") != topic_id
                and (topic_id in (item.get("targets") or ()) or not item.get("targets"))
            ]
            if not candidates:
                return ""
            if len(candidates) > 1:
                if any(item.get("back") is True for item in candidates):
                    ids = "、".join(str(item.get("id") or "?") for item in candidates)
                    return f"未自动绑定交回：本轮有多条涉及该目标的协调请求（{ids}）存在歧义，请在派活时传 request_id 明确指定"
                return ""
            chosen = candidates[0]
            if chosen.get("back") is not True:
                return ""
    elif chosen.get("back") is not True:
        return ""

    integrator = str(chosen.get("thread") or "")
    root_msg = str(chosen.get("source_message_id") or "")
    root_key = str(chosen.get("source_job_key") or root_msg)
    root_job_id = int(chosen.get("source_job_id") or 0)
    if not integrator or not root_msg:
        return ""
    if not _topic_in_project(state, pid, integrator) or not _topic_in_project(state, pid, topic_id):
        return "未自动绑定交回：发起或目标话题的专项归属已变更"
    if after is None:
        from covey.core.jobs import topic_job_records
        from covey.core.statuses import ENDED

        after = max(
            (int(row.get("job_id") or 0) for row in topic_job_records(state, topic_id, chat_id=chat)
             if row.get("status") in ENDED),
            default=0,
        )
    root = {
        "message_id": root_msg,
        "job_key": root_key,
        "job_id": root_job_id,
        "words": str(chosen.get("owner_words") or ""),
    }
    from types import SimpleNamespace

    topics_mgr = getattr(env, "topics", None)
    default_app = getattr(topics_mgr, "apps", {}).get(getattr(topics_mgr, "default", "")) if topics_mgr else None
    base_ctx = default_app.harness.context if default_app is not None else SimpleNamespace(state_dir=state)
    found = feature.hand_back(
        base_ctx, chat, root=root, integrator=integrator, helper=topic_id,
        text=text or str(chosen.get("ask") or ""), after=after,
    )
    label = topic_label(state, integrator) or "发起的话题"
    if found.get("refused"):
        return f"没能约好做完交回 {label}（{found['refused']}）：结果需到该话题查看"
    return f"它做完 Bridge 会把结论交回 {label}，{label} 接着合起来交给主人，你不用转述、不用等"


def project_topic_start(env, request):
    pid, record = lead(env, request)
    active(record, "开新话题")
    state = Path(env.state_dir)
    chosen_req, req_err = _resolve_lead_request_for_dispatch(state, pid, request, None)
    if req_err:
        return reply(False, req_err)
    args = {**request.args, "user_requested": request.args.get("user_requested") is True}
    if not str(args.get("workspace") or "").strip():
        inherited_ws = projects.default_workspace(state, record)
        if inherited_ws:
            args["workspace"] = inherited_ws
    answer = butler_topics.topic_start(env, dataclasses.replace(request, args=args))
    topic = answer.get("data", {}).get("topic_id")
    if topic:
        # Guard against duplicate membership when a replayed request belongs to a topic that has since moved or left.
        current_owner = projects.topic_project(state, topic)
        if current_owner is not None and current_owner.id == pid:
            projects.add_member(env.state_dir, pid, topic)  # Again for a request that ran before: once only.
        acted(env, pid, request, "start")
        if chosen_req is not None:
            project_lead.record_lead_request_dispatch(
                state, pid, str(chosen_req.get("id") or ""), topic, str(request.job_key or ""),
            )
        back_note = link_lead_back(
            env, pid, request, topic, text=str(request.args.get("prompt") or ""), after=0, chosen=chosen_req,
        )
        if back_note:
            answer = {**answer, "text": butler_topics.joined(answer["text"], back_note)}
        answer = files_left(env, request, answer)
    return answer if answer.get("ok") else {**answer, "text": "没有开出话题：" + answer["text"]}


ADOPT_REFUSED = (
    "不能在没有主人明确要求时自行把专项外的普通话题收进来；"
    "若主人已明确要求收进，可在主人直接对话的这一轮调用，或在唤醒轮填 evidence（msg:<消息 id> 或 ask:<问题 token>）；"
    "只读参考外部普通话题请用 topic_read。"
)


def _adopt_authorized(env, state: Path, record: dict, request) -> bool:
    """Whether the lead's current call has owner authorization to adopt external ordinary topics into ``record``:
    either this turn itself was triggered by the owner (direct Feishu/Web message or butler hand-on ``main-...``),
    or an owner supplement was delivered into this running lead job, or explicit ``evidence`` (msg:<id> / ask:<token>) checks out."""
    from covey.core.state import read_json

    if _goal_change_authorized(env, state, record, request, 0.0):
        return True
    job_key = str(getattr(request, "job_key", "") or "")
    if not job_key:
        return False
    deliv_dir = state / "interaction-deliveries"
    if deliv_dir.is_dir():
        prefixes = (*project_lead.OWNER_PREFIXES, "main-")
        for dpath in deliv_dir.glob("*.json"):
            drec = read_json(dpath, None)
            if not isinstance(drec, dict) or str(drec.get("job_key") or "") != job_key:
                continue
            if drec.get("status") in ("sent", "read", "submitting", "held") and str(drec.get("message_id") or "").startswith(prefixes):
                return True
    return False


def take_in(env, chat, pid, topic, why_text, *, verb="收进") -> str:
    """Join an external ordinary topic into project ``pid`` under ``by='lead'`` via ``project_members.join_topic``.
    Returns '' when joined, else the refusal reason (other project's, lead's, butler's, proxy's, or owner-removed ``never_auto``)."""
    from covey.app.project_members import join_topic, wanted_topics

    state = Path(env.state_dir)
    label = topic_label(state, topic) or topic[:8]
    joins, refused = wanted_topics(env, chat, [topic])
    if refused or joins != [topic]:
        why = refused[0]["why"] if refused else "不是主人私聊里的普通话题"
        return f"{label} {why}，不能从这里{verb}。"
    if proposals.never_auto(state, topic):
        return f"{label} 被主人移出过专项，不能从这里收进来；要它进专项，请主人自己决定。"
    try:
        join_topic(
            state,
            pid,
            topic,
            why=" ".join(str(why_text or "").split())[:80] or "按主人要求收进专项",
            by="lead",
            log=getattr(getattr(env, "runtime", None), "log", None),
        )
    except (ValueError, KeyError) as exc:
        return f"{label} 收不进这个专项：{exc}。"
    tidy = getattr(env, "tidy", None)
    if tidy is not None:
        tidy.show_joined(topic, pid)
    return ""


def project_topic_add(env, request):
    """Adopt one or more external ordinary topics into this project when explicitly requested by the owner, without steering them."""
    pid, record = lead(env, request)
    active(record, "收进话题")
    state = Path(env.state_dir)
    if not _adopt_authorized(env, state, record, request):
        return reply(False, ADOPT_REFUSED)
    chat = env.chat()
    if not chat:
        return reply(False, "找不到主人的私聊会话")
    raw = request.args.get("threads")
    if raw is None:
        raw = request.args.get("topics")
    if isinstance(raw, str):
        refs = [p.strip() for p in re.split(r"[\s,，、;；]+", raw) if p.strip()]
    elif isinstance(raw, (list, tuple)):
        refs = [str(p or "").strip() for p in raw if str(p or "").strip()]
    else:
        refs = []
    if not refs:
        raise ValueError("threads 不能为空：列出要收进这个专项的话题 T 号（如 [\"T147\", \"T151\"]）")
    if len(refs) > 10:
        raise ValueError("一次最多收进 10 个话题")
    why_note = " ".join(str(request.args.get("why") or "").split())[:80] or "按主人要求收进专项"
    existing = set(record.get("threads") or ())
    joined_labels, already_labels, refused_lines = [], [], []
    for ref in refs:
        found = butler_topics.topic_ref(env, chat, ref)
        if isinstance(found, str):
            refused_lines.append(f"{ref}：{found}")
            continue
        tid = found[0]
        lbl = topic_label(state, tid) or tid[:8]
        if tid in existing:
            if lbl not in already_labels:
                already_labels.append(lbl)
            continue
        err = take_in(env, chat, pid, tid, why_note, verb="收进专项")
        if err:
            refused_lines.append(err)
        else:
            existing.add(tid)
            joined_labels.append(lbl)
    if joined_labels:
        acted(env, pid, request, "add")
    parts = []
    if joined_labels:
        parts.append(f"已把 {'、'.join(joined_labels)} 收进专项（不打断在跑的任务）。")
    if already_labels:
        parts.append(f"{'、'.join(already_labels)} 本来就在这个专项里。")
    if refused_lines:
        parts.append("未收进：" + "；".join(refused_lines))
    ok = bool(joined_labels or already_labels) and not (refused_lines and not joined_labels and not already_labels)
    return reply(ok, " ".join(parts) or "没有可收进的话题。", joined=joined_labels, already=already_labels, refused=refused_lines)


def project_topic_send(env, request):
    pid, record = lead(env, request)
    active(record, "给话题加话")
    chat = env.chat()
    found = butler_topics.find_topic(env, chat, request.args.get("thread"))
    if isinstance(found, str):
        return reply(False, found)
    wrong = butler_handoff.choice_error(request.args.get("attachments"))
    if wrong:
        return reply(False, wrong)
    topic = found[1].topic_id
    state = Path(env.state_dir)
    if topic not in (record.get("threads") or ()):
        label = topic_label(state, topic) or topic[:8]
        if not _adopt_authorized(env, state, record, request):
            return reply(
                False,
                f"{label} 不是这个专项的话题，不能在没有主人明确要求时自行收进或加话"
                "（只读参考请用 topic_read；若主人已明确要求收进，请填 evidence 如 msg:<消息 id>）。",
            )
        refused = take_in(
            env,
            chat,
            pid,
            topic,
            f"负责人按主人要求收进并加话：{' '.join(str(request.args.get('text') or '').split())[:60]}",
            verb="加话",
        )
        if refused:
            return reply(False, refused)
    chosen_req, req_err = _resolve_lead_request_for_dispatch(state, pid, request, topic)
    if req_err:
        return reply(False, req_err)
    call_text = str(request.args.get("text") or "")
    target_label = topic_label(state, topic) or topic[:8]
    from covey.core.jobs import topic_job_records
    from covey.core.statuses import ENDED
    prior_ended = max(
        (int(row.get("job_id") or 0) for row in topic_job_records(state, topic, chat_id=chat)
         if row.get("status") in ENDED),
        default=0,
    )
    args = {"topic": topic, "text": request.args.get("text"), "note": request.args.get("note"),
            "attachments": request.args.get("attachments"), "_expected_project_id": pid}
    send_req = dataclasses.replace(request, args=args)
    expected_mid = "main-" + butler_topics.request_token(send_req)
    lead_job_key = str(request.job_key or "")
    chosen_rid = str(chosen_req.get("id") or "") if chosen_req is not None else ""
    work_id = str(request.args.get("work_id") or (chosen_req.get("work_id") if chosen_req else "") or "").strip()

    if chosen_req is not None:
        # 1. Reconcile any prior intent/dispatch of this exact lead_request to this target (AGENTS rule 1).
        prev_state, prev_entry = project_lead.reconcile_lead_request_dispatch(state, pid, chosen_rid, topic)
        if prev_state == "done":
            back_note = ""
            if chosen_req.get("back") is True and not (prev_entry or {}).get("back_linked"):
                back_note = link_lead_back(
                    env, pid, request, topic, text=call_text,
                    after=int((prev_entry or {}).get("prior_ended") or 0), chosen=chosen_req,
                )
                try:
                    project_lead.record_lead_request_dispatch(
                        state, pid, chosen_rid, topic, lead_job_key,
                        message_id=str((prev_entry or {}).get("message_id") or ""),
                        text=call_text, prior_ended=int((prev_entry or {}).get("prior_ended") or 0),
                        back_linked=True, work_id=work_id,
                    )
                except OSError:
                    pass
            msg = f"未重复派活：协调请求 {chosen_rid} 已向 {target_label} 派过任务，无需重发。"
            return reply(False, butler_topics.joined(msg, back_note) if back_note else msg)
        if prev_state == "uncertain":
            return reply(
                False,
                f"未重复派活：协调请求 {chosen_rid} 上一次向 {target_label} 派活结果不确定，"
                "请先用 topic_read 核对目标话题最新任务，严禁盲目重发。",
                uncertain=True,
            )

        # 2. If this is a late lead_request after a claimed thread_end of the same source job, check whether the
        #    exact same work was already dispatched via that thread_end; if so, only supplement hand_back without re-enqueuing.
        src_job_key = str(chosen_req.get("source_job_key") or "")
        if src_job_key and chosen_req.get("late_after_claimed_by"):
            prior_src_state, prior_src_entry = project_lead.find_prior_source_dispatch(
                state, pid, src_job_key, topic, call_text, str(chosen_req.get("ask") or ""),
                call_work_id=work_id,
            )
            if prior_src_state == "done":
                back_note = ""
                if chosen_req.get("back") is True:
                    back_note = link_lead_back(
                        env, pid, request, topic, text=call_text,
                        after=int((prior_src_entry or {}).get("prior_ended") or 0), chosen=chosen_req,
                    )
                try:
                    project_lead.record_lead_request_dispatch(
                        state, pid, chosen_rid, topic, lead_job_key,
                        request_call_id=str(request.id),
                        message_id=str((prior_src_entry or {}).get("message_id") or ""),
                        text=call_text, prior_ended=int((prior_src_entry or {}).get("prior_ended") or 0),
                        back_linked=bool(back_note), work_id=work_id,
                    )
                except OSError:
                    pass
                prev_turn = str((prior_src_entry or {}).get("job_key") or "前序轮次")
                msg = f"未重复派活：该来源任务的相同事项已由前序轮次（{prev_turn}）派给 {target_label} 处理。"
                return reply(False, butler_topics.joined(msg, back_note) if back_note else msg)
            if prior_src_state == "uncertain":
                reason_hint = (
                    "前序派活记录缺少完整摘要且疑似截断，无法判定是否重复"
                    if (prior_src_entry or {}).get("legacy_truncated")
                    else f"前序轮次针对该来源任务向 {target_label} 的派活结果不确定"
                )
                return reply(
                    False,
                    f"未重复派活：{reason_hint}，请先用 topic_read 核对目标话题最新任务，勿重复派活。",
                    uncertain=True,
                )

        # 3. Persist pre-dispatch submitting intent BEFORE calling topic_send (AGENTS rule 1).
        blk_state, _ = project_lead.begin_lead_request_dispatch(
            state, pid, chosen_rid, topic, lead_job_key,
            request_call_id=str(request.id), message_id=expected_mid, text=call_text, prior_ended=prior_ended,
            work_id=work_id,
        )
        if blk_state == "done":
            return reply(False, f"未重复派活：协调请求 {chosen_rid} 已向 {target_label} 派过任务，无需重发。")
        if blk_state == "uncertain":
            return reply(
                False,
                f"未重复派活：协调请求 {chosen_rid} 上一次向 {target_label} 派活结果不确定，请先核对目标话题最新任务。",
                uncertain=True,
            )

    # Also record submitting intent on any thread_end receipts taken by this turn so a late lead_request of the same
    # source job can accurately detect whether the exact same work was already dispatched via thread_end.
    taken_te_ids = [
        str(item.get("id") or "") for item in project_lead.taken_receipts(state, pid, lead_job_key)
        if item.get("kind") == "thread_end" and item.get("source_job_key") and item.get("id")
    ] if lead_job_key else []
    if taken_te_ids:
        project_lead.begin_thread_end_dispatch(
            state, pid, taken_te_ids, topic, lead_job_key,
            request_call_id=str(request.id), message_id=expected_mid, text=call_text, prior_ended=prior_ended,
            work_id=work_id,
        )

    try:
        answer = butler_topics.topic_send(env, send_req)
    except Exception:
        if chosen_req is not None:
            project_lead.settle_lead_request_dispatch(
                state, pid, chosen_rid, topic, request_call_id=str(request.id), message_id=expected_mid, uncertain=True,
            )
        if taken_te_ids:
            project_lead.settle_thread_end_dispatch(
                state, pid, taken_te_ids, topic, request_call_id=str(request.id), message_id=expected_mid, uncertain=True,
            )
        raise

    if answer.get("ok"):
        acted(env, pid, request, "send")
        if taken_te_ids:
            project_lead.settle_thread_end_dispatch(
                state, pid, taken_te_ids, topic, request_call_id=str(request.id), message_id=expected_mid, ok=True,
            )
        back_note = link_lead_back(
            env, pid, request, topic, text=call_text, after=prior_ended, chosen=chosen_req,
        )
        if chosen_req is not None:
            try:
                project_lead.record_lead_request_dispatch(
                    state, pid, chosen_rid, topic, lead_job_key,
                    request_call_id=str(request.id), message_id=expected_mid, text=call_text,
                    prior_ended=prior_ended, back_linked=bool(back_note), work_id=work_id,
                )
            except OSError as exc:
                # The pre-dispatch submitting intent remains persisted on disk with expected_mid so any retry reconciles
                # against the actual enqueued job instead of blind-resending.
                return reply(
                    False,
                    f"向 {target_label} 派活后回写登记失败（{type(exc).__name__}），结果未确认；"
                    "请先用 topic_read 核对目标话题最新任务，勿重复派活。",
                    uncertain=True,
                )
        if back_note:
            answer = {**answer, "text": butler_topics.joined(answer["text"], back_note)}
        answer = files_left(env, request, answer)
    else:
        is_uncertain = project_lead.answer_uncertain(answer)
        if chosen_req is not None:
            project_lead.settle_lead_request_dispatch(
                state, pid, chosen_rid, topic, request_call_id=str(request.id), message_id=expected_mid,
                uncertain=is_uncertain,
            )
        if taken_te_ids:
            project_lead.settle_thread_end_dispatch(
                state, pid, taken_te_ids, topic, request_call_id=str(request.id), message_id=expected_mid,
                ok=False, uncertain=is_uncertain,
            )
    return answer


def files_left(env, request, answer):
    if request.args.get("attachments") is not None:
        return answer
    files = butler_handoff.asked(env.state_dir, request.job_key).attachments
    if not files:
        return answer
    return {**answer, "text": answer["text"] + f" 主人这一轮的附件（{butler_handoff.summary(files)}）没有转给它。"
            "要它看，用 project_topic_send 点名 attachments（如 [\"图片 1\"]）。"}


STOP_NOTE = "负责人按主人的意思停了这个话题"


def project_topic_stop(env, request):
    """Stop one member topic for the owner: its queued and running tasks (app/project_clicks.py ``stop_tasks``, forwarded to the
    task runner as a stop on the card is), then the question it waits on and its waiting turn, as a switch of configuration voids
    them (app/binding.py ``retire_open_questions``, here ``cancelled`` with the reason ``lead_stop``). The topic stays in
    the project's list and counts as ended. No lock is held across a call."""
    from covey.app import binding, project_clicks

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
    stopped = project_clicks.stop_tasks(app.controls, ctx, [topic], chat, f"lead-stop-{request.id}", by="lead")
    why = " ".join(str(request.args.get("why") or "").split())[:120]
    binding.retire_open_questions(env.topics, app, ctx, chat, reason="lead_stop", job_status="cancelled", by="lead",
                                  message=STOP_NOTE + (f"：{why}" if why else ""))
    from covey.app.launch import close_open_launches
    launches = close_open_launches(ctx, chat, getattr(env, "messenger", None), STOP_NOTE)
    acted(env, pid, request, "stop")
    cards = f"，没开工的启动卡收掉 {launches} 张" if launches else ""
    return reply(True, f"已停掉 {label}：请 {stopped} 个任务停下（在跑的命令可能要过一会儿才停），等主人回答的问题已收掉{cards}；"
                 "它仍记在专项里、算结束。要接着做，用 project_topic_send。", stopped=stopped, launches=launches, topic_id=topic)


def project_coordinate(env, request):
    pid, record = lead(env, request)
    active(record, "协调")
    if record.get("expired") or not record.get("coordinating") or not projects.autowake_enabled():
        return reply(False, "只有启用自动唤醒的幕僚长能协调专项。")
    other = request.args.get("pid")
    target = steward.target_of(env.state_dir, record, other)
    if not target or target.get("expired") or target["state"] != projects.ACTIVE:
        return reply(False, "只能协调主人交办且仍在做的专项，不能重开、转移或接管。")
    if steward.quiet(env.state_dir, target):
        return reply(False, "副线静默中，不唤醒负责人。")
    text = text_of(request.args, strict=True)
    gate = project_gates.hit([{"question": text}])
    if gate:
        return reply(False, f"涉及「{gate}」，不能作为协调建议下发，仍需原专项向主人确认。")
    body = f"幕僚长的协调建议（非主人指令，不授予权限，不改变承诺）：{text}"
    digest = hashlib.blake2s(f"{request.job_key}:{text}".encode(), digest_size=12).hexdigest()
    receipt = project_lead.add_receipt(env.state_dir, other, "coordinate", body, receipt_id="coordinate-" + digest)
    acted(env, pid, request, "coordinate")
    return reply(True, f"已交给「{target['name']}」负责人，尚未核对执行结果。", receipt=receipt["id"])


def project_note(env, request):
    pid, record = lead(env, request)
    args = request.args
    if args.get("kind") == "ask":
        return project_ask(env, dataclasses.replace(request, args={
            "summary": text_of(args), "questions": [{"id": "ask", "question": text_of(args)}]}))
    kind = args.get("kind") if args.get("kind") in KINDS else "note"
    report, decision = args.get("report") is True, args.get("decision") is True
    text = text_of(args, limit=project_lead.NOTE_TEXT, strict=True, lines=True)
    item = project_lead.entry(text, limit=None, lines=True, report=report, kind=kind, job=request.job_key)

    def change(data):
        logged = {**item, "text": cut(" ".join(item["text"].split()), project_lead.TEXT), "report": False}
        for field, row, kept in (("notes", item, project_lead.NOTES_KEPT),
                                 *((("decisions", logged, project_lead.DECISIONS_KEPT),) if decision else ())):
            rows = data.get(field)
            rows = data[field] = rows if isinstance(rows, list) else []
            rows.append(row)
            del rows[:-kept]
    projects.update(env.state_dir, pid, change)
    shown = ("，会按风格告诉主人" if project_lead.reportable(record.get("style"), kind) else "，按风格不会打扰主人") if report else ""
    return reply(True, f"已记在专项卡上{shown}" + ("；也记进了决定日志" if decision else "") + "。", id=item["id"], report=report)


def _words(value, limit=0) -> str:
    text = value.strip() if isinstance(value, str) else ""
    return text[:limit] if limit else text


def ask_question(raw, index) -> dict:
    """One question of ``project_ask`` as a card takes it; ValueError saying what is wrong with it."""
    where = f"第 {index} 题"
    if not isinstance(raw, dict):
        raise ValueError(f"{where}要是一个对象（id、question…）")
    qid, words = " ".join(str(raw.get("id") or "").split()), _words(raw.get("question"), 500)
    if not qid or not words:
        raise ValueError(f"{where}要有 id 和 question")
    made = {"id": qid, "question": words}
    if _words(raw.get("kind"), 40):
        made["kind"] = _words(raw.get("kind"), 40)
    for name, limit in (("header", 40), ("context", 300), ("background", 300), ("evidence", 300), ("cost", 200)):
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
        options.append(item)
    if options:
        made["options"] = options
    return made


_ASK_TOPIC_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])T[1-9]\d{0,5}(?![A-Za-z0-9_])")


def _allowed_source_topics(state: Path, record: dict) -> set[str]:
    """Member topics belonging to ``record`` (and, for a steward, all coordinated sub-projects' leads and members)."""
    allowed = {tid for tid in (record.get("threads") or ()) if isinstance(tid, str) and tid}
    if "coordinating" in record:
        for sub_pid in record.get("coordinating") or ():
            if not isinstance(sub_pid, str) or not sub_pid:
                continue
            sub = projects.read_record(state, sub_pid)
            if not sub:
                continue
            sub_lead = str(sub.get("lead_topic_id") or "")
            if sub_lead:
                allowed.add(sub_lead)
            allowed.update(tid for tid in (sub.get("threads") or ()) if isinstance(tid, str) and tid)
    return allowed


def _resolve_ask_sources(env, record: dict, raw_sources, lead_topic: str) -> list[str]:
    """Validate and resolve explicit ``source_topics`` passed to ``project_ask`` into deduplicated topic ids.
    Steward records (``is_steward`` / ``coordinating``) may reference topics across their coordinated sub-projects."""
    if raw_sources is None:
        return []
    if not isinstance(raw_sources, list):
        raise ValueError("source_topics 要是话题 T 号或 topic_id 列表")
    state = Path(env.state_dir)
    chat = str(record.get("chat_id") or env.chat() or "")
    is_steward = "coordinating" in record
    allowed = _allowed_source_topics(state, record)
    resolved: list[str] = []
    seen: set[str] = set()
    for raw in raw_sources:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("source_topics 里的每一项都要是非空的话题 T 号或 topic_id")
        ref = raw.strip()
        num_match = re.fullmatch(r"[Tt]?(\d{1,6})", ref)
        if num_match:
            num = int(num_match.group(1))
            tid = butler_topics.numbered_topic(state, chat, num) if chat else ""
            if not tid:
                found = find_topic_by_number(state, num)
                if found and (is_steward or not chat or str(found.get("chat_id") or "") == chat or found["topic_id"] in allowed):
                    tid = str(found["topic_id"])
            if not tid:
                raise ValueError(f"source_topics 找不到话题 {ref}")
        else:
            if "/" in ref or "\\" in ref or ref.startswith("."):
                raise ValueError(f"source_topics 找不到话题 {ref}")
            meta = read_object(topic_file(state, ref))
            if not meta or (not is_steward and chat and str(meta.get("chat_id") or "") != chat and ref not in allowed):
                raise ValueError(f"source_topics 找不到话题 {ref}")
            tid = ref
        if tid == lead_topic:
            raise ValueError("source_topics 请填写成员话题 T 号，不要填写负责人自己的话题")
        if tid not in seen:
            seen.add(tid)
            resolved.append(tid)
    return resolved


def _turn_woken_topics(state: Path, pid: str, job_key_str: str, job: dict, lead_topic: str) -> list[str]:
    """Member topic ids that woke this lead turn (from taken inbox receipts and handoff_ref), deduplicated in order."""
    found: list[str] = []
    seen: set[str] = set()
    for item in project_lead.taken_receipts(state, pid, job_key_str):
        tid = str(item.get("thread") or "").strip() if isinstance(item, dict) else ""
        if tid and tid != lead_topic and tid not in seen:
            seen.add(tid)
            found.append(tid)
    href = job.get("handoff_ref")
    frm = str(href.get("from_room") or "") if isinstance(href, dict) else ""
    if frm.startswith("topic:"):
        tid = frm[6:].strip()
        if tid and tid != lead_topic and tid not in seen:
            seen.add(tid)
            found.append(tid)
    return found


def _has_explicit_topic_ref(asked: list[dict], summary: str) -> bool:
    """Whether ``summary`` or any question in ``asked`` already names a T-number or deploy/approval topics."""
    if summary and _ASK_TOPIC_NUM_RE.search(summary):
        return True
    for q in asked:
        for scope_key in ("deploy", "approval"):
            scope = q.get(scope_key)
            if isinstance(scope, dict) and any(isinstance(t, str) and t.strip() for t in (scope.get("topics") or ())):
                return True
        for field in ("question", "context", "background", "evidence", "cost"):
            val = q.get(field)
            if isinstance(val, str) and _ASK_TOPIC_NUM_RE.search(val):
                return True
    return False


def pending_asks(state_dir, topic) -> list:
    """The lead's questions still waiting for the owner in its topic ``topic`` (origin ASK_ORIGIN), oldest first."""
    records = sorted((record for _, record in directory_store(Path(state_dir) / "questions").query(topic_id=topic, status="pending")
                      if record.get("origin") == ASK_ORIGIN and not triage.held(record)),
                     key=lambda record: (int(record.get("job_id") or 0), record.get("created_at") or 0))
    return [dict(question) for record in records for question in record.get("questions") or () if isinstance(question, dict)]


def merged(*groups) -> list:
    found = {}
    for group in groups:
        for question in group:
            found[str(question.get("id") or "")] = question
    return list(found.values())


def project_ask(env, request):
    """Ask the owner: the questions go into the lead turn's checkpoint, under its lock, with the lead's questions still
    pending and those an earlier call of this turn wrote (``merged``, at most ASK_MAX); the card is made at turn end."""
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "问主人"))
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
    lead_topic = str(job.get("topic_id") or "")
    older = pending_asks(state, lead_topic)
    path = checkpoint_file(state, request.job_key)
    summary = _words(request.args.get("summary"), CARD_SUMMARY_CHARS)
    resolved_sources = _resolve_ask_sources(env, record, request.args.get("source_topics"), lead_topic)
    woken_topics = _turn_woken_topics(state, pid, request.job_key, job, lead_topic)
    auto_linked = False
    if not resolved_sources and not _has_explicit_topic_ref(asked, summary) and len(woken_topics) == 1:
        resolved_sources = [woken_topics[0]]
        auto_linked = True
    with resource_lock("checkpoint", path):
        cp = read_checkpoint(path)
        current = [q for q in cp.get("questions") or () if isinstance(q, dict)] if cp.get("origin") == ASK_ORIGIN else []
        questions = merged(older, current, asked)
        if len(questions) > ASK_MAX:
            ids = "、".join(q["id"] for q in merged(older, current))
            raise ValueError(f"连同还没答的（{ids}）一共 {len(questions)} 题，超过 {ASK_MAX} 题：先精简，"
                             "或用同一个 id 改写旧题；主人已在别处定了、或已经过时的旧卡，先用 project_ask_close 收掉")
        kept_summary = summary or (str(cp.get("summary") or "").strip() if current else "")
        prior_sources = [s for s in (cp.get("source_topics") or ()) if isinstance(s, str) and s.strip()] if current else []
        merged_sources = list(dict.fromkeys([*prior_sources, *resolved_sources]))
        question = kept_summary or (cp.get("question") if current else "") or questions[0]["question"]
        cp.update(requires_user=True, origin=ASK_ORIGIN, questions=questions, question=question)
        if kept_summary:
            cp["summary"] = kept_summary
        if merged_sources:
            cp["source_topics"] = merged_sources
        if auto_linked and not prior_sources:
            cp["source_topics_auto"] = True
        elif resolved_sources and not auto_linked:
            cp.pop("source_topics_auto", None)
        write_private_text(path, json.dumps(cp, ensure_ascii=False))
    acted(env, pid, request, "ask")
    kept = [q["id"] for q in older if q["id"] in {question["id"] for question in questions}]
    auto_note = f"；已自动关联唯一触发来源 {topic_label(state, resolved_sources[0]) or resolved_sources[0][:8]}" if auto_linked else ""
    return reply(True, f"已记下 {len(questions)} 题，这一轮结束时 Bridge 发问题卡给主人（任何汇报风格都发，进“等你”）"
                 + (f"；还没答的 {'、'.join(kept)} 并进了这张卡，旧卡会收起" if kept else "")
                 + auto_note
                 + "。不用在回复里再问一遍；主人答了会接着叫你。", questions=[q["id"] for q in questions])


def project_ask_close(env, request):
    """Close a card of the lead's own asks the owner settled elsewhere or the work made moot (T1043)."""
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "收问题卡") + "专项结束时没答的问题卡已经自动收起了。")
    why = text_of(request.args, "reason", limit=120)
    opened = project_end.lead_asks(env.state_dir, record)
    if not opened:
        return reply(True, "你没有还在等主人回答的问题卡，没有要收的。", closed=0)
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
    app, ctx = project_end.lead_app(Path(env.state_dir), str(record["lead_topic_id"]), getattr(env, "topics", None))
    teller = env.topics if getattr(getattr(env, "topics", None), "runtime", None) is not None else env
    closed = binding.retire_open_questions(teller, app, ctx, str(record["chat_id"]), reason="lead_closed",
                                           message="负责人收起了这组问题：" + why, tokens={target["token"]}, note=why)
    if not closed:
        return reply(False, f"问题卡 {target['token']} 刚被回答或收起了，没有改。", closed=0)
    acted(env, pid, request, "close_ask")
    return reply(True, f"已收起问题卡 {target['token']}（{len(target.get('questions') or ())} 题），它不在主人的“等你”里了；"
                 "这不算主人的回答，也不算同意或授权：还要他定的，用 project_ask 再问。", closed=1, token=target["token"])


def _ts_of(value) -> float:
    from covey.core.state import epoch_seconds

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(epoch_seconds(value) or 0.0)


def _goal_change_authorized(env, state: Path, record: dict, request, locked_at: float) -> bool:
    """Whether updating an already-written ``lead_goal`` is backed by a newer owner message or owner answer."""
    from covey.core import board_read
    from covey.core.jobs import find_job_record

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
            qrec = read_object(qpath) if qpath.is_file() else {}
            ans_at = _ts_of(qrec.get("answered_at")) or _ts_of(qrec.get("updated_at")) or _ts_of(qrec.get("created_at"))
            by_party = (qrec.get("answer_by") or {}).get("party") if isinstance(qrec.get("answer_by"), dict) else ""
            if (qrec.get("topic_id") in project_topics and qrec.get("status") == "answered"
                    and by_party in ("", "owner") and triage.state(qrec) not in {triage.ANSWERED, triage.BOUNCED} and ans_at > locked_at):
                return True
    return False


def project_goal(env, request):
    """The project's goal as the lead keeps it: the record's ``lead_goal`` {text, at, job}. Once written, changing it requires
    a newer owner turn or explicit ``evidence`` (msg:<id> or ask:<token>) so the lead cannot silently widen or shrink the goal."""
    pid, record = lead(env, request)
    active(record, "改专项目标")
    text = text_of(request.args)
    state = Path(env.state_dir)
    existing = record.get("lead_goal") if isinstance(record.get("lead_goal"), dict) else None
    if existing and str(existing.get("text") or "").strip():
        if str(existing.get("text") or "").strip() == text:
            return reply(True, "专项的目标没变：" + text)
        locked_at = float(existing.get("at") or 0.0)
        if not _goal_change_authorized(env, state, record, request, locked_at):
            return reply(
                False,
                "专项的目标已锁定，不能在没有主人新要求的情况下自行修改或扩大范围。"
                "若主人已在消息或问题卡中改了要求，请填 evidence（msg:<消息 id> 或 ask:<问题 token>）；"
                "若推进中长出了独立的另一件事，请用 project_branch 分出新专项，或先用 project_ask 问主人。",
            )

    def change(data):
        prev = data.get("lead_goal")
        if isinstance(prev, dict) and prev.get("text"):
            hist = list(data.get("goal_history") or ())
            hist.append(dict(prev))
            data["goal_history"] = hist[-20:]
        data["lead_goal"] = {"text": text, "at": time.time(), "job": str(request.job_key or "")}
    projects.update(env.state_dir, pid, change)
    return reply(True, "已记下专项的目标：" + text)


def project_remember(env, request):
    pid, record = lead(env, request)
    kind = request.args.get("kind")
    if kind not in MEMORY_KINDS:
        raise ValueError("kind 要是 " + "、".join(OFFERED_KINDS) + " 之一")
    text, kind = text_of(request.args), project_memory.kind_of(kind)
    state = Path(env.state_dir)
    if any(row["kind"] == kind and row["text"] == text for row in project_memory.tombstones(state, record)):
        raise ValueError("主人删掉过这条专项记忆，不再记回去。")
    if SNAPSHOT.search(text):
        raise ValueError(SNAPSHOT_REFUSED)
    item, new = project_memory.add(state, pid, text, kind, "lead", origin={"job": str(request.job_key or "")})
    if not new:
        return reply(True, f"专项记忆里已有这条（{item['id']}），没有重复记。", id=item["id"], new=False)
    return reply(True, f"已记进专项记忆（{item['id']}）：{item['text']}", id=item["id"], new=True)


def revise_refusal(action, entry, other=None) -> str:
    """Why the lead may not ``action`` (update, supersede or retire) the line ``entry`` (a row with its meta), '' when it may."""
    facts = memory.describe(entry)
    if facts["asserted_by"] != turn_source.PARTY_OWNER:
        return ""
    if facts["layer"] == memory.RULE or entry["kind"] == "constraint":
        return "这是主人的长期约定（或他明确留下的限制），负责人不能改、替代或作废；要改请问主人，由主人自己在专项卡上改。"
    if action == "retire":
        return ""
    if action == "update":
        return "这是主人的当前决定，不能改正文；办完了用 retire 收进历史，主人有了新的答复就用 supersede（by 写那条新答复的 id）。"
    newer = other is not None and memory.describe(other)["asserted_by"] == turn_source.PARTY_OWNER and other.get("at", 0) > entry.get("at", 0)
    return "" if newer else "这是主人的当前决定，只能被主人更新的答复替代：by 写那条新答复的 id；负责人自己写的新条不行，请问主人。"


def project_memory_revise(env, request):
    """Update, replace or put away a line of the project's memory (core/project_memory.py update, supersede, retire)."""
    pid, _ = lead(env, request)
    args = request.args
    action, entry_id = str(args.get("op") or ""), str(args.get("id") or "").strip()
    if action not in REVISE_ACTIONS:
        raise ValueError("op 要是 " + "、".join(REVISE_ACTIONS) + " 之一")
    if not entry_id:
        raise ValueError("id 不能为空：写专项记忆那一条开头〔〕里的 id")
    kind, why = args.get("kind"), " ".join(str(args.get("why") or "").split())
    if kind and kind not in MEMORY_KINDS:
        raise ValueError("kind 要是 " + "、".join(OFFERED_KINDS) + " 之一")
    text = " ".join(str(args.get("text") or "").split())[:project_lead.TEXT]
    if text and SNAPSHOT.search(text):
        raise ValueError(SNAPSHOT_REFUSED)
    common = {"why": why, "origin": {"job": str(request.job_key or "")}, "allow": revise_refusal}
    state = Path(env.state_dir)
    try:
        if action == "update":
            row = project_memory.update(state, pid, entry_id, text=text, kind=kind or "", **common)
            return reply(True, f"已改专项记忆（{row['id']}）：{row['text']}。改之前的原文留在修改记录里。", id=row["id"])
        if action == "supersede":
            old, new, made = project_memory.supersede(state, pid, entry_id, text=text, kind=kind or "",
                                                      by=str(args.get("by") or "").strip(), **common)
            return reply(True, f"已用{'新写的' if made else '已有的'}（{new['id']}）{new['text']} 替代 {old['id']}；"
                         "旧的收进历史，不再每轮带上，仍可查。", id=new["id"], old=old["id"], new=made)
        row = project_memory.retire(state, pid, entry_id, **common)
        return reply(True, f"已把专项记忆（{row['id']}）收进历史，不再每轮带上，仍可查：{row['text']}", id=row["id"])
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
    if projects.style_keep_enabled():
        project_lead.keep_style(env.state_dir, now)  # The next project starts from it.
    return reply(True, "已改风格：" + "；".join(f"{name}={value}" for name, value in now.items()), style=now)


def project_finish(env, request):
    pid, record = lead(env, request)
    if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
        raise ValueError(ended_words(record, "再收尾"))
    gate = finish_gate(record)
    if gate:
        return reply(False, gate, gate="owner_first")
    written = text_of(request.args, "summary", limit=project_lead.NOTE_TEXT, strict=True, lines=True)
    outstanding, notes = steward.finish_status(env.state_dir, record)
    if outstanding:
        return reply(False, "还不能收尾，以下专项未结束：" + "、".join(outstanding), gate="coordinating")
    if notes:
        written += "\n未计为交付：" + "；".join(notes)
    summary = " ".join(written.split())
    live = project_lead.live_members(env.state_dir, record)
    if live:
        return reply(False, f"还有话题在做或等主人（{'、'.join(live)}），不能收尾：等它们结束，或先处理掉。", live=live)
    reviewing = project_review.active_review_members(env.state_dir, record)
    if reviewing:
        return reply(False, f"还有话题的独立复核未收敛（{'、'.join(reviewing)}），不能提前收尾：请等复核完成后再收尾。",
                     gate="review", reviewing=reviewing)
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
    _, retired = project_end.end(env.state_dir, pid, projects.DONE, summary, also=change, topics=getattr(env, "topics", None),
                                 spare=request.job_key, log=getattr(getattr(env, "runtime", None), "log", None))
    dropped = [entry for entry in checklist.items(record) if entry["state"] == checklist.DROPPED] \
        if turn_source.enabled() else []
    told = ("；目标检查表里主人说不做的：" + "；".join(f"{entry['id']}「{cut(entry['criterion'], 40)}」（{cut(entry['gap'], 40)}）"
                                              for entry in dropped) + "，汇报里写明") if dropped else ""
    closed = f"；你问主人还没答的 {len(retired)} 张问题卡已收起" if retired else ""
    return reply(True, f"专项已记为完成：{summary}{told}{closed}", state=projects.DONE)


def _member_ref(env, record, ref, where, state, chat) -> tuple[str, str]:
    found = butler_topics.find_topic(env, chat, ref)
    if isinstance(found, str):
        return "", f"{where}：{found}"
    if found[1].topic_id not in (record.get("threads") or ()):
        label = topic_label(state, found[1].topic_id) or found[1].topic_id[:8]
        return "", f"{label} 不是这个专项的话题：请换成专项里交付这一条的话题。"
    return found[1].topic_id, ""


def project_progress(env, request):
    """Only a project's own lead may import delivery evidence or attach a decision."""
    pid, record = lead(env, request)
    if not progress.enabled() or "coordinating" in record:
        return reply(False, "未开启专项进展")
    state, args = Path(env.state_dir), request.args
    job = find_job_record(state, request.job_key) or {}
    topic = job.get("topic_id")
    if not topic or record.get("lead_topic_id") != topic or topic_redaction(state, topic):
        return reply(False, "当前负责人无法访问专项进展")
    search = str(args.get("search") or "")[:60]
    try:
        if "import_job" in args:
            active(record, "补录进展")
            number = args["import_job"]
            if type(number) is not int or not 0 < number < 10**18 or "choice" in args:
                return reply(False, "请单独传入要补录的任务号")
            source = find_job_record(state, str(number)) or {}
            member = source.get("topic_id")
            if (member not in record.get("threads", ()) or str(source.get("job_id")) != str(number)
                    or source.get("chat_id") != job.get("chat_id") or source.get("status") != "done"):
                return reply(False, "找不到本专项的已交付任务")
            path = source.get("checkpoint_path")
            project_context.collect_progress(state, pid, member, source, read_checkpoint(Path(path)) if path else {})
            search = f"p{number}."
        elif any(k in args for k in ("choice", "reason", "parents", "next")):
            active(record, "记录取舍")
            progress.decide(state, pid, topic, str(job["job_id"]), args, time.time())
            search = args["id"]
        graph = progress.view(state, projects.read_record(state, pid))
        lines = progress.for_lead(graph, search or str(args.get("id") or ""))
    except ValueError as exc:
        return reply(False, str(exc))
    if "import_job" in args and not lines:
        return reply(False, "没有可补录的本专项证据，请核对归入时间和检查点")
    return reply(True, "当前采用 " + (graph["current"] or "尚未确定") + "\n" + (lines or "暂无匹配的尝试"),
                 revision=graph["revision"])


def project_checklist(env, request):
    """The project's 目标检查表 (core/project_checklist.py, 协作 on). The old items done that made room past the ceiling go
    to the archive after the write (``checklist.flush_archive``)."""
    pid, record = lead(env, request)
    if not turn_source.enabled():
        return reply(False, CHECKLIST_OFF)
    state = Path(env.state_dir)
    rows = request.args.get("items") if isinstance(request.args.get("items"), list) else []
    close = request.args.get("close_gaps") if isinstance(request.args.get("close_gaps"), list) else []
    read_id = str(request.args.get("read_id") or "").strip()
    if read_id:
        if rows or close:
            return reply(False, "按编号查询不能同时修改目标检查表。")
        if not any(item["id"] == read_id for item in checklist.items(record)):
            return reply(False, "当前目标检查表里没有这个编号。")
        return reply(True, project_lead.checklist_block(state, record, project_lead.member_rows(state, record),
                                                        detail=True, read_id=read_id))
    if rows or close:
        active(record, "改目标检查表")
        chat, wanted = env.chat(), []
        for row in rows:
            row = dict(row) if isinstance(row, dict) else row
            if isinstance(row, dict):
                where = str(row.get("id") or "新条目")
                if str(row.get("topic") or "").strip():
                    tid, err = _member_ref(env, record, row["topic"], where, state, chat)
                    if err:
                        return reply(False, err)
                    row["topic"] = tid
                if isinstance(row.get("topics"), list):
                    resolved = []
                    for ref in row["topics"]:
                        if str(ref or "").strip():
                            tid, err = _member_ref(env, record, ref, where, state, chat)
                            if err:
                                return reply(False, err)
                            resolved.append(tid)
                    row["topics"] = resolved
            wanted.append(row)
        receipts, changed = project_lead.inbox_items(state, pid), []

        def change(data):
            changed[:] = checklist.apply(data, wanted, close, receipts=receipts, job=request.job_key, titled=True)
        try:
            record = projects.update(state, pid, change)
        except ValueError as exc:
            return reply(False, f"目标检查表没有改：{exc}")
        try:
            checklist.flush_archive(state, pid, record)
        except OSError as exc:  # The record is written: the items moved out wait in it for the next call.
            env.runtime.log(f"checklist archive not written project={pid[:8]}: {type(exc).__name__}")
    else:
        changed = []
    text = project_lead.checklist_block(state, record, project_lead.member_rows(state, record), detail=True)
    head = f"已更新目标检查表（{'、'.join(changed)}）。" if changed else ""
    long = checklist.long_titles(checklist.items(record), changed)
    if long:
        head += LONG_TITLE.format(ids="、".join(long))
    left, gaps = checklist.unmet(record, project_lead.inbox_items(state, pid))
    return reply(True, head + "\n" + text if head else text, unmet=[item["id"] for item in left], gaps=[gap["id"] for gap in gaps])


def held_topic(env, request, record):
    """(app, context, chat) of the member topic ``thread`` names; ValueError saying why not."""
    chat = env.chat()
    if "coordinating" in record:
        row = triage_flow.reviewed_question(env.state_dir, record, request.args.get("token"))
        target = triage_flow.question_target(env, row)
        if not target or chat != row["chat_id"]:
            raise ValueError("原问题现场不可用。")
        return *target, chat
    found = butler_topics.find_topic(env, chat, request.args.get("thread"))
    if isinstance(found, str):
        raise ValueError(found)
    app, ctx, _ = found
    if ctx.topic_id not in (record.get("threads") or ()):
        raise ValueError(f"{topic_label(Path(env.state_dir), ctx.topic_id) or ctx.topic_id[:8]} 不是这个专项的话题。")
    return app, ctx, chat


def project_answer(env, request):
    """Answer the member topic's held choice question for the owner (app/triage.py answer).
    Supports two modes for a project lead:
    - ``evidence`` (default): with 协作 on (COVEY_COLLAB=1) or ``evidence`` given, checks owner grounds first.
    - ``reversible``: low-risk reversible implementation details without binding historical owner words, with required
      ``reason``; strictly refused on red-line / direction / goal / habit questions and always refused for steward."""
    pid, record = lead(env, request)
    reviewing = "coordinating" in record
    if not reviewing and not triage.enabled():
        return reply(False, TRIAGE_OFF)
    active(record, "替主人答题")
    mode = str(request.args.get("mode") or triage.MODE_EVIDENCE).strip().lower()
    reason = str(request.args.get("reason") or "").strip()
    if reviewing and mode != triage.MODE_EVIDENCE:
        return reply(False, "幕僚长不能按可逆原则代答，只能凭来源专项有效的主人依据代答。", refused="mode")
    if not reviewing and mode not in triage.MODES:
        return reply(False, "mode 只能是 evidence（凭主人依据）或 reversible（低风险可逆代拍板）。", refused="mode")
    if not reviewing and mode == triage.MODE_REVERSIBLE and not reason:
        return reply(False, "按可逆原则代答必须写清 reason（为什么属于低风险可逆实现细节、如需改回怎么处理）。", refused="reason")
    try:
        app, ctx, chat = held_topic(env, request, record)
    except ValueError as exc:
        return reply(False, str(exc))
    found = []
    if not reviewing and mode == triage.MODE_EVIDENCE and (turn_source.enabled() or "evidence" in request.args):
        try:
            found = triage_flow.grounds(env, record, request.args.get("evidence"))
        except ValueError as exc:
            return reply(False, f"没有替主人答：{exc}", refused="evidence")
    try:
        extra = {"token": request.args["token"], "evidence": request.args.get("evidence")} if reviewing else {"mode": mode, "reason": reason}
        done = triage_flow.answer(env, app, ctx, chat, record, request.args.get("answers"), f"lead-{request.id}", found, **extra)
    except ValueError as exc:
        return reply(False, str(exc))
    acted(env, pid, request, "answer_reversible" if (not reviewing and mode == triage.MODE_REVERSIBLE) else "answer")
    if reviewing:
        if done["status"] == "pending":
            return reply(True, "已提交代答并等待原任务确认送达，请勿重复提交。", status="pending")
        if done["status"] != "answered":
            return reply(False, "回答尚未确认送达，请勿重复提交。", status=done["status"])
        return reply(True, f"已回填原题并记下依据：{done['line']}", status="answered")
    if done["status"] == "uncertain":
        return reply(False, f"{done['label']} 的回答已保存，但送达状态未确认：先用 topic_read 核对，别再答一次。", status="uncertain")
    if done["status"] == "pending":
        return reply(True, f"已把回答交给 {done['label']} 的任务进程：{done['line']}。它还没确认收到；"
                     f"{triage.ANSWERING} 秒内没送到，问题会转给主人（专项卡的分流记录会写）。先别再答一次。", status="pending")
    if mode == triage.MODE_REVERSIBLE:
        return reply(True, f"已按可逆原则静默代答 {done['line']}（不弹窗打扰主人，已记在专项卡的分流记录里，主人可点“不对”一键纠正）。",
                     status=done["status"], mode=mode)
    return reply(True, f"已替主人答了 {done['line']}（话题照常往下做，记在专项卡的分流记录里，主人可以点“不对”纠正）。", status=done["status"])


def project_bounce(env, request):
    """Bounce a member topic's held question back to the topic itself (never into the owner's 等你), injecting the bounce
    reason and requirements so the topic self-checks, self-fixes, or fills in missing decision background."""
    pid, record = lead(env, request)
    if "coordinating" in record:
        return reply(False, "幕僚长不能打回原话题问题，请凭依据代答或转给主人。")
    if not triage.enabled():
        return reply(False, TRIAGE_OFF)
    active(record, "打回话题问题")
    reason = str(request.args.get("reason") or "").strip()
    if not reason:
        return reply(False, "reason 不能为空：请写清打回理由与需要话题自行排查或补齐的内容。")
    require = str(request.args.get("require") or "").strip()
    try:
        app, ctx, chat = held_topic(env, request, record)
    except ValueError as exc:
        return reply(False, str(exc))
    try:
        done = triage_flow.bounce(env, app, ctx, chat, record, reason, f"lead-bounce-{request.id}", require=require)
    except ValueError as exc:
        msg = str(exc)
        return reply(False, msg, **({"refused": "bounce_limit"} if "连续被打回" in msg else {}))
    acted(env, pid, request, "bounce")
    if done["status"] == "uncertain":
        return reply(False, f"{done['label']} 的打回指令已保存，但送达状态未确认：先用 topic_read 核对，别再打回一次。",
                     status="uncertain", count=done["count"], limit=done["limit"])
    if done["status"] == "pending":
        return reply(True, f"已把打回要求（待确认第 {done['count']}/{done['limit']} 次）交给 {done['label']} 的任务进程，正在等它确认收到；"
                     "确认送达后会记入专项卡分流记录，未转给主人，先别重复打回。", status="pending", count=done["count"], limit=done["limit"])
    return reply(True, f"已打回给 {done['label']}（第 {done['count']}/{done['limit']} 次，未转给主人，已记在专项卡分流记录）："
                 "原话题将按要求自查、修复或补齐背景后继续推进。", status=done["status"], count=done["count"], limit=done["limit"])


def project_escalate(env, request):
    """Hand the member topic's held question to the owner now, with ``why`` on the card (app/triage.py escalate)."""
    pid, record = lead(env, request)
    reviewing = "coordinating" in record
    if not reviewing and not triage.enabled():
        return reply(False, TRIAGE_OFF)
    why = text_of(request.args, "why", limit=400)
    # Persisted in full for the 1-minute decision page; cards/question_cards.py ``lead_notes`` compresses card display to 120 chars.
    extra = {key: " ".join(str(request.args.get(key) or "").split())[:limit]
             for key, limit in (("context", 2000), ("recommend", 400), ("if_not", 1000))}
    if not reviewing:
        # Backward-compatible aliases for structured decision-context fields (background/evidence/cost).
        bg = " ".join(str(request.args.get("background") or "").split())[:2000]
        if bg:
            if not extra["context"]:
                extra["context"] = bg
            elif bg != extra["context"]:
                extra["background"] = bg
        cost = " ".join(str(request.args.get("cost") or "").split())[:1000]
        if cost:
            if not extra["if_not"]:
                extra["if_not"] = cost
            elif cost != extra["if_not"]:
                extra["cost"] = cost
        ev = " ".join(str(request.args.get("evidence") or "").split())[:2000]
        if ev:
            extra["evidence"] = ev
    extra = {key: value for key, value in extra.items() if value}
    if reviewing:
        try:
            row = triage_flow.reviewed_question(env.state_dir, record, request.args.get("token"))
        except ValueError as exc:
            return reply(False, str(exc))
        labels = {" ".join(str(o.get("label") or "").split())[:100]
                  for q in row.get("questions") or () if isinstance(q, dict)
                  for o in q.get("options") or () if isinstance(o, dict)}
        if len(extra) != 3 or extra["recommend"] not in labels:
            return reply(False, "请写清跨专项判断、推荐选项原文和不选的代价。")
        sent = triage_flow.escalate(env, row, why, by="steward", project=pid, skip_answering=True, **extra)
        if sent:
            acted(env, pid, request, "escalate")
        return reply(sent, "原题已转给主人。" if sent else "未确认发卡，请核对原题。", sent=sent)
    try:
        app, ctx, chat = held_topic(env, request, record)
    except ValueError as exc:
        return reply(False, str(exc))
    rows = [(path, row) for path, row in triage_flow.held_questions(env.state_dir, {ctx.topic_id})
            if not row.get("steward") and triage.of(row).get("project") == pid]
    if not rows:
        return reply(False, "这个话题现在没有交给你的问题（可能已经转给主人，或超过 3 分钟了）。")
    sent = [triage_flow.escalate(env, row, why, by="lead", **extra) for _, row in rows]
    acted(env, pid, request, "escalate")
    label = topic_label(Path(env.state_dir), ctx.topic_id) or ctx.topic_id[:8]
    return reply(True, f"已转给主人：{label} 的问题卡" + ("已发出。" if all(sent) else "还没发出去，系统会请主人重新投递。"), sent=all(sent))


DOWNGRADE_MAX = 1
DOWNGRADE_WHY = 200
DOWNGRADE_OFF = "话题优先没有开（COVEY_TOPIC_FIRST）：负责人不能自己把专项降为普通话题；要降，请主人在专项卡上点「不要专项」。"
DOWNGRADE_NO_CARD = "专项卡还没发出来，Bridge 找不到这个专项的负责人话题，没有降：先照常推进，或请主人在专项卡上点「不要专项」。"
DOWNGRADE_AWAY = ("叫醒你的这一轮主人不在场，没有降级：降了以后这个话题的结论没有地方发给主人。用 project_note（kind 写 milestone、"
                  "report 为 true）告诉主人这件事只有一条线、建议降为普通话题，主人点专项卡上的「不要专项」就降；或者等主人在场的那一轮再降。")


def owner_there(state_dir, job_key) -> bool:
    """Whether the lead's turn ``job_key`` is one the owner is in (not a background auto-wake without the owner)."""
    record = find_job_record(Path(state_dir), job_key) if job_key else None
    if not record:
        return False
    if not projects.is_wake(record.get("message_id")):
        return True
    return bool(record.get("owner_present"))


def project_downgrade(env, request):
    """话题优先 (COVEY_TOPIC_FIRST=1): a lead that found the work one line downgrades its project (at most DOWNGRADE_MAX
    topics) back to an ordinary topic, sparing the calling turn."""
    from covey.app import lead_harness, project_clicks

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
                     "照常收口。", topics=labels)
    found = lead_harness.target(env.topics, state, record.get("lead_topic_id"), str(record.get("chat_id") or ""), pid,
                                allow_alias=True)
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
        nxt = (f"{labels[0]} 现在是普通话题，自己做完；你在主人在场的一轮里开它、给它加话的，它的结论照常直接发给主人。"
               f"回复里一句话告诉主人降了、{labels[0]} 接着做，然后结束这一轮。")
    else:
        nxt = "它没有话题，这件事还没交给任何话题：回复里告诉主人，请他对管家说一句由管家开普通话题，然后结束这一轮。"
    return reply(True, "专项已降为普通话题，专项卡缩成一行，之后不会再叫醒你。" + nxt, topics=labels, said=said)


def project_branch(env, request):
    """Split/branch an independent new project out of the current project, carrying long-term memory seeds."""
    pid, record = lead(env, request)
    active(record, "分出新专项")
    projects_feat = getattr(env, "projects", None)
    if projects_feat is None:
        from covey.app.projects import Projects
        projects_feat = Projects(env)
    answer = projects_feat.branch(request, pid, record, request.args or {})
    if answer.get("ok"):
        acted(env, pid, request, "branch")
    return answer


TOOLS = {"project_topic_start": project_topic_start, "project_topic_add": project_topic_add,
         "project_topic_send": project_topic_send,
         "project_topic_stop": project_topic_stop, "project_coordinate": project_coordinate,
         "project_note": project_note, "project_ask": project_ask, "project_ask_close": project_ask_close,
         "project_goal": project_goal, "project_remember": project_remember, "project_memory_revise": project_memory_revise,
         "project_style": project_style, "project_finish": project_finish, "project_answer": project_answer,
         "project_bounce": project_bounce, "project_escalate": project_escalate, "project_checklist": project_checklist,
         "project_progress": project_progress,
         "project_downgrade": project_downgrade, "project_branch": project_branch}
