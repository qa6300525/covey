"""管家的专项工具 (docs/butler.md, COVEY_PROJECTS=1): ``projects_list``, ``project_send`` and ``projects_tidy`` (``TOOLS``, listed to the butler
when COVEY_PROJECTS=1, the last with COVEY_PROJECT_TIDY too, core/butler_tool_specs.py), handlers as app/butler_env.py describes them.

- ``projects_list``: the chat's projects and the proposals 整理专项 left for the owner, in the 看板's words.
- ``project_send`` hands the owner's words to a project's lead as a turn the owner started (a supplement to the turn it is in, else its
  next turn), the existing topics in its ``topics`` joined to the project first (``take_topics``); once a request (its record in the
  butler's request path, app/butler_topics.py).
- ``projects_tidy`` starts 整理专项 (app/project_tidy.py start).

The lead has its own tools (app/project_tools.py): ``butler_only`` refuses these to a lead's job. Rule 6 (AGENTS.md): a steer that may have
arrived is never sent twice."""
from __future__ import annotations

import time
from pathlib import Path

from covey.app import lane_routing, project_facts
from covey.app.project_lead import lead_target  # noqa: F401
from covey.app.butler_env import arg_text, reply
from covey.core import butler_opened, lanes, project_proposals, projects
from covey.core.butler_opened import done
from covey.core.jobs import find_job_record
from covey.core.state import read_object
from covey.core.text import cut
from covey.core.topics import remember_topic_message, topic_label


NO_CHAT = "还不知道主人和机器人的私聊（主人还没在私聊里发过消息），没有执行。"
OFF_WORDS = "专项没有开（COVEY_PROJECTS）。"
STATE_WORDS = {projects.ACTIVE: "在做", projects.PAUSED: "停住", projects.DONE: "做完", projects.CANCELLED: "已取消"}
FOLDED_WORDS = "收起"  # A project paused for being idle (core/projects.py ``folded``): the state the butler hears.
LISTED_ENDED = 3  # Projects that ended, listed after the ones that are on.
LISTED_PAUSED = 30  # Projects stopped or folded away, listed after the ones on: the newest; folded ones pile up over months.


def butler_only(env, request):
    """A refusal (the answer), or None when the call is the butler's: the lead has its own tools."""
    from covey.app import butler_topics

    if not projects.enabled():
        return reply(False, OFF_WORDS)
    if butler_topics.lead_of(env, request) is not None:
        return reply(False, "负责人不用这个工具：它只管自己的专项，话题用 project_topic_start、project_topic_send。")
    return None


def projects_list(env, request):
    refused = butler_only(env, request)
    if refused is not None:
        return refused
    state, chat = Path(env.state_dir), env.chat()
    found = projects.records(state, chat)
    # The ones on first, then the stopped and folded ones, each the most recently changed first; of those not on, the
    # LISTED_PAUSED newest (the rest are still found by name, ``find_project``).
    newest = lambda record: -float(record.get("updated_at") or 0)  # noqa: E731
    active = sorted((record for record in found if projects.state_of(record) == projects.ACTIVE), key=newest)
    paused = sorted((record for record in found if projects.state_of(record) == projects.PAUSED), key=newest)
    live, unlisted = [*active, *paused[:LISTED_PAUSED]], len(paused[LISTED_PAUSED:])
    ended = [record for record in found if projects.state_of(record) not in (projects.ACTIVE, projects.PAUSED)][-LISTED_ENDED:]
    # The proposals waiting for him, said the same way as the 看板.
    waiting = []
    if project_proposals.enabled():
        waiting = project_proposals.waiting(state)  # As the 看板 lists them (app/digest.py projects_view).
    pending = ("；还有 " + str(len(waiting)) + " 个提议等主人定（在看板的专项区）：" + "、".join(
        f"「{cut(record.get('name'), 20)}」（{'、'.join(topic_label(state, topic) or topic[:6] for topic in record.get('topics') or ())}）"
        for record in waiting[:6])) if waiting else ""
    if not live and not ended:
        return reply(True, "还没有专项" + (pending or "。"), count=0, waiting=len(waiting))
    rows = []
    show_lane = lanes.enabled()
    for record in [*live, *ended]:
        note = project_facts.lead_note(record)
        rec_lane = projects.effective_lane(record) if (show_lane or projects.lane_of(record)) else ""
        lane_part = f" · {lanes.label(rec_lane)}" if rec_lane else ""
        if "coordinating" in record:
            followed = list(record.get("coordinating") or ())
            detail = f"幕僚长（跟进 {len(followed)} 个专项：{'、'.join(followed)}）" if followed else "幕僚长（委托已结束）"
        else:
            threads = "、".join(topic_label(state, topic) or topic[:6] for topic in record.get("threads") or ()) or "还没有话题"
            detail = f"话题 {threads}"
        rows.append(f"{record['id']} · {cut(record.get('name'), 30)} · {FOLDED_WORDS if projects.folded(record) else STATE_WORDS.get(projects.state_of(record), projects.state_of(record))}"
                    f"{lane_part} · {detail}" + (f" · 最近：{cut(note, 40)}" if note else ""))
    if unlisted:
        rows.append(f"另有 {unlisted} 个更早停住或收起的专项没列出：project_send 的 pid 写它名字里的几个字也能交给它")
    listed_projects = []
    for record in [*live, *ended]:
        item = {"id": record["id"], "name": record.get("name"), "state": projects.state_of(record)}
        rec_lane = projects.effective_lane(record) if (show_lane or projects.lane_of(record)) else ""
        if rec_lane:
            item["lane"] = rec_lane
        if "coordinating" in record:
            item["is_steward"] = True
            item["coordinating"] = list(record.get("coordinating") or ())
        listed_projects.append(item)
    return reply(True, "\n".join(rows) + (f"\n{pending.lstrip('；')}" if pending else ""), count=len(found), waiting=len(waiting),
                 projects=listed_projects)


def find_project(state, chat, ref):
    """The record ``ref`` names (its id, an id's start, or its name when only one has it) among the chat's that are on or
    finished (the owner's words open a finished one again, project_send); a str saying why not."""
    text = " ".join(str(ref or "").split())
    if not text:
        return "pid 不能为空：用 projects_list 查专项的 id。"
    found = [record for record in projects.records(state, chat) if projects.state_of(record) in (projects.ACTIVE, projects.PAUSED, projects.DONE)]
    for same in (lambda record: record["id"] == text, lambda record: record["id"].startswith(text),
                 lambda record: text in str(record.get("name") or "")):
        matches = [record for record in found if same(record)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return f"「{text}」对得上不止一个专项：{'、'.join(record['id'] for record in matches)}，给完整的 id。"
    return f"没有在做或做完的专项「{text}」：用 projects_list 查 id。"


def lead_prompt(name, text, owner, items=(), *, keep=()) -> str:
    """What the lead's model gets when the butler hands it the owner's words (the Bridge's note, the butler's task text, the
    owner's own words quoted, and any attachments carried): a turn the owner started, not a wake-up. ``keep``: where words too
    long to stand in it are kept (butler_handoff.py ``quote_block``)."""
    from covey.app.butler_handoff import NOTE, ONLY_THIS, quote_block, summary
    from covey.core.attachments import attachment_block

    parts = [f"{NOTE} 主人在私聊里对专项「{name}」说了话，由管家转给你；这是主人触发的一轮，不是自动唤醒，你的回复会由 Bridge "
             "发给主人：回复先用一两句写结论、你做了什么调整，不要展开推理。"
             f"按他的意思调整专项：开话题、给话题加话、记决定或改风格就用 project_* 工具。{ONLY_THIS}",
             "管家整理的说明：\n" + text]
    if owner.words or owner.model_words or items:
        block = quote_block(owner, keep)
        quoted = [block] if block else []
        if items:
            quoted.append(f"附件：{summary(items)}（见下方“收到的附件”；转给专项的话题时填 project_topic_start / project_topic_send 的 attachments）")
        if quoted:
            parts.append("\n".join(quoted))
    if items:
        parts.append("\n".join(attachment_block(items)))
    return "\n\n".join(parts)


def project_send(env, request):
    """Hand the owner's words to a project's lead: a supplement to the turn it is in, else its next turn (message id
    "main-<token>": the owner's, not a wake-up). Once a request."""
    from covey.app import butler_handoff, butler_topics, project_lead, steward
    from covey.core import topic_first
    from covey.core.history_storage import append_history
    from covey.core.steer import SteerRefused, SteerUncertain

    refused = butler_only(env, request)
    if refused is not None:
        return refused
    chat, state = env.chat(), Path(env.state_dir)
    if not chat:
        return reply(False, NO_CHAT)
    text = arg_text(request.args.get("text"))
    if not text:
        return reply(False, "text 不能为空：写这次交给负责人的事。")
    if butler_handoff.choice_error(request.args.get("attachments")):
        return reply(False, butler_handoff.choice_error(request.args.get("attachments")))
    turn_owner = butler_handoff.asked(state, request.job_key)
    if butler_handoff.message_error(request.args.get("message"), turn_owner):
        return reply(False, butler_handoff.message_error(request.args.get("message"), turn_owner))
    path, token = butler_opened.record_path(state, request), butler_opened.request_token(request)
    saved = read_object(path)
    if saved.get("answer"):
        return saved["answer"]
    record = find_project(state, chat, request.args.get("pid"))
    if isinstance(record, str):
        return reply(False, record)
    name, lead, mid = cut(record.get("name"), 30) or "专项", record["lead_topic_id"], "main-" + token
    found = lead_target(env, record)
    if found is None:
        return reply(False, f"专项「{name}」的负责人话题读不到，这次没有转。")
    app, ctx = found
    owner, picked = butler_handoff.chosen(turn_owner, request.args.get("message"), request.args.get("attachments"))
    appended_names, appended_ids = [], []
    if "coordinate" in request.args:
        job = find_job_record(state, request.job_key)
        if (not job or job.get("chat_id") != chat or not project_lead.owner_message(job)
                or not env.runtime.access.owner_turn(chat, job.get("sender_id"))):
            return reply(False, "只有主人本人可以把专项交给幕僚长。")
        if request.args.get("topics"):
            return reply(False, "幕僚长只协调已有专项，不把话题收进来。")
        if "coordinating" not in record:
            return reply(False, "只能向幕僚长追加跟进专项，普通专项不支持 coordinate。")
        try:
            added_scope, added_targets = steward.append_assign(state, chat, record, request.args["coordinate"], owner.words)
            steward.apply_append(state, chat, record["id"], added_scope, added_targets)
        except ValueError as exc:
            return reply(False, str(exc))
        appended_ids = list(added_scope)
        appended_names = [str(item.get("name") or item["id"]) for item in added_targets]
    if projects.state_of(record) == projects.DONE:  # His words through the butler: a finished project opens again (the steer below
        from covey.app import project_loop  # reaches no owner_turn).
        try:
            projects.update(state, record["id"], project_loop.owner_spoke)
        except (KeyError, ValueError, OSError):
            return reply(False, f"专项「{name}」已收尾，重开没有成功，这次没有转。")
    joined, unjoined = take_topics(env, chat, record, request.args.get("topics"))
    msg_num = butler_handoff.message_number(request.args.get("message"))
    # No ``topic_id``: the readers of main-thread/opened (core/butler_opened.py) take a record with one for a topic the request handed
    # on to, and the lead is not one (it is not relayed, has no T number and no thread of its own).
    note = {"request": request.id, "job_key": request.job_key, "chat_id": chat, "lead_topic_id": lead, "project_id": record["id"],
            "at": time.time(), **({"message": msg_num} if topic_first.enabled() and msg_num is not None else {})}
    butler_opened.save(path, note)
    items = butler_handoff.carry(picked, butler_topics.media_dir(ctx), turn_owner.roots) if picked else []
    sent = lead_prompt(name, text, owner, items, keep=(state, lead, mid))
    taken = ((f"已追加跟进专项：{'、'.join(f'「{n}」' for n in appended_names)}。" if appended_names else "")
             + (f"收进专项的话题：{'、'.join(joined)}（不打断它们）。" if joined else "")
             + (f"没收进：{'；'.join(unjoined)}。把这些告诉主人。" if unjoined else ""))
    shown = butler_handoff.shown(owner, text, items)
    data = {"project_id": record["id"], "lead_topic_id": lead, **({"added": appended_ids} if appended_ids else {})}
    def _queue_append_wakeup() -> None:
        if not appended_ids:
            return
        names_text = "、".join(f"{pid}「{pname}」" for pid, pname in zip(appended_ids, appended_names))
        project_lead.add_receipt(
            state, record["id"], "owner_choice",
            f"主人追加交办了以下专项：{names_text}。请核对进展并纳入跟进。",
        )

    job = butler_topics.live_turn(app, ctx, chat)
    if job is not None:
        remember_topic_message(state, lead, chat, mid)
        try:
            saved = app.steering.deliver_steer(ctx, job, sent, mid, shown=shown,
                                               requeue={"text": shown, "prompt": sent})
        except SteerUncertain as exc:
            if appended_ids:
                _queue_append_wakeup()
                return done(path, note, reply(
                    False,
                    f"{taken}补充可能已送到专项「{name}」负责人的任务 #{job.job_id}，送达没有确认（{exc}）；"
                    "已写入收件箱回执，当前轮结束后将自动唤醒处理，不会重发，无需再次传 coordinate 重试。",
                    **data, uncertain=True, receipt_queued=True,
                ))
            return done(path, note, reply(False, f"补充可能已送到专项「{name}」负责人的任务 #{job.job_id}，送达没有确认（{exc}）；"
                                        "不会重发，别再转一次。", **data, uncertain=True))
        except SteerRefused as exc:  # Nothing was sent (rule 6).
            if appended_ids:
                _queue_append_wakeup()
                return done(path, note, reply(
                    True,
                    f"{taken}专项「{name}」负责人正在跑的任务 #{job.job_id} 暂不接受补充（{exc}）；"
                    "已写入收件箱回执，当前轮结束后将自动唤醒处理，无需再次传 coordinate 重试。",
                    **data, steered=False, receipt_queued=True,
                ))
            return done(path, note, reply(False, f"没有送进专项「{name}」负责人正在跑的任务 #{job.job_id}：{exc}。没有发出；"
                                        "等这一轮结束后再转。", **data))
        return done(path, note, reply(True, f"已转给专项「{name}」的负责人："
                                          f"{butler_topics.steered_words(job, saved)}。{taken}", **data, steered=True))
    if not (find_job_record(state, mid) or app.runtime.jobs.settling(mid)):
        append_history(ctx.history_path, "user", shown, {"message_id": mid})
        if app.submission.enqueue_chat_job(ctx, shown, chat, mid, prompt_content=sent, title=name) is None:
            if appended_ids:
                _queue_append_wakeup()
                return done(path, note, reply(
                    False,
                    f"{taken}已写入收件箱回执，待模型配置确认后将自动唤醒处理；"
                    "当前未能立即提交下一轮（模型配置无法确认），无需再次传 coordinate 重试。",
                    **data, receipt_queued=True,
                ))
            return done(path, note, reply(False, f"专项「{name}」负责人的下一轮没有提交：模型配置无法确认。", **data))
    return done(path, note, reply(True, f"已转给专项「{name}」的负责人：它开了新的一轮，结果会由 Bridge 发给主人。{taken}",
                                **data, steered=False))


def take_topics(env, chat, record, raw) -> tuple:
    """project_send's ``topics``: each an ordinary topic of the chat joined to the project as the butler's (app/project_members.py
    join_topic, ``by`` "butler": its running turn and the question it waits on are left as they are, the lead gets a ``joined``
    receipt) and its cards marked 已归进 · 移出; ([the T numbers joined], [each one not joined, with why])."""
    from covey.app.project_members import join_topic, wanted_topics

    if not raw:
        return [], []
    state = Path(env.state_dir)
    joins, refused = wanted_topics(env, chat, raw)
    joined, unjoined = [], [f"{item['ref']}，{item['why']}" for item in refused]
    for topic in joins:
        label = topic_label(state, topic) or topic[:8]
        try:
            join_topic(state, record["id"], topic, why="主人让管家收进来", by="butler", log=env.runtime.log)
        except (ValueError, KeyError) as exc:
            unjoined.append(f"{label}，{exc}")
            continue
        joined.append(label)
        tidy = getattr(env, "tidy", None)
        if tidy is not None:
            tidy.show_joined(topic, record["id"])
    return joined, unjoined


def projects_tidy(env, request):
    """整理专项 now (app/project_tidy.py start), in its own thread: what the butler tells the owner (started, or how far the one
    running has got)."""
    refused = butler_only(env, request)
    if refused is not None:
        return refused
    tidy = getattr(env, "tidy", None)
    if tidy is None or not project_proposals.enabled():
        return reply(False, "整理专项没有开（COVEY_PROJECT_TIDY）。")
    scope = " ".join(str(request.args.get("scope") or "").split())[:40]
    words = tidy.start(origin="butler", scope=scope)
    return reply(words == project_proposals.STARTED_WORDS or words.startswith(project_proposals.BUSY_PREFIX), words, scope=scope)


def project_lane(env, request):
    """Switch a project's lane between main (主线) and side (副线); callable by both butler and project lead."""
    from covey.app import butler_topics

    if not projects.enabled():
        return reply(False, OFF_WORDS)
    if not lanes.enabled():
        return reply(False, "主线/副线白天免打扰未开启（COVEY_SIDE_QUIET）。")
    state, chat = Path(env.state_dir), env.chat()
    wanted = lanes.normalize(request.args.get("lane"))
    if not wanted:
        return reply(False, "lane 只能是 main（主线）或 side（副线）。")
    lead = butler_topics.lead_of(env, request)
    ref = arg_text(request.args.get("pid") or request.args.get("project"), 80)
    if lead is not None:
        if ref and ref != lead[0]:
            return reply(False, "负责人只能切换自己当前专项的主线/副线。")
        record = projects.read_record(state, lead[0])
        if not record:
            return reply(False, "没有找到当前专项。")
    else:
        if not chat:
            return reply(False, NO_CHAT)
        record = find_project(state, chat, ref)
        if isinstance(record, str):
            return reply(False, record)
    saved, changed = projects.set_lane(state, record["id"], wanted)
    if not saved:
        return reply(False, "没有找到对应专项。")
    synced = lane_routing.sync_project_topics_lane(state, saved, wanted)
    counts = projects.lane_counts(state, saved.get("chat_id") or chat)
    name = cut(saved.get("name") or saved["id"], 30)
    verb = "已将" if changed else "本来就是"
    text = (f"{verb}专项「{name}」（{saved['id']}）设为「{lanes.label(wanted)}」"
            f"（当前活跃专项：主线 {counts[lanes.MAIN]} 个、副线 {counts[lanes.SIDE]} 个）。")
    return reply(True, text, project_id=saved["id"], lane=wanted, changed=changed,
                 synced_topics=synced, lane_counts=counts)


TOOLS = {"projects_list": projects_list, "project_send": project_send, "projects_tidy": projects_tidy,
         "project_lane": project_lane}
