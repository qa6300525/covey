"""管家的专项工具 (docs/butler.md, COVEY_PROJECTS=1): ``projects_list``, ``project_send`` and ``projects_tidy`` (``TOOLS``, listed to the butler
when COVEY_PROJECTS=1, the last with COVEY_PROJECT_TIDY too, core/butler_tool_specs.py), handlers as app/butler/butler_env.py describes them.

- ``projects_list``: the chat's projects and the proposals 整理专项 left for the owner, in the 看板's words; with 话题优先 on
  (core/topic_first.py) each project on or stopped with its 进度一行 (app/project/project_facts.py progress_line), as the snapshot has it.
- ``project_send`` hands the owner's words to a project's lead as a turn the owner started (a supplement to the turn it is in, else its
  next turn), the existing topics in its ``topics`` joined to the project first (``take_topics``); once a request (its record in the
  butler's request path, app/butler/butler_topics.py).
- ``projects_tidy`` starts 整理专项 (app/project/project_tidy.py start).

The lead has its own tools (app/project/project_tools.py): ``butler_only`` refuses these to a lead's job. Rule 6 (AGENTS.md): a steer that may have
arrived is never sent twice."""
from __future__ import annotations

import time
from pathlib import Path

from covey.app import lane_routing
from covey.app.butler import butler
from covey.app.project import project_facts
from covey.app.butler.butler_env import arg_text, reply
from covey.core import avatars, butler_opened, lanes, limits, project_library, project_proposals, projects, topic_first, turn_source
from covey.core.butler_opened import done
from covey.core.jobs import find_job_record
from covey.core.state import read_object
from covey.core.text import cut
from covey.core.topics import move_topic_message, topic_label


NO_CHAT = "还不知道用户和机器人的私聊（用户还没在私聊里发过消息），没有执行。"
OFF_WORDS = "专项没有开（COVEY_PROJECTS）。"
STATE_WORDS = {projects.ACTIVE: "在做", projects.PAUSED: "停住", projects.DONE: "做完", projects.CANCELLED: "已取消"}
FOLDED_WORDS = "收起"  # A project paused for being idle (core/projects.py ``folded``): the state the butler hears.
LISTED_ENDED = limits.PROJECT_LIST_ENDED  # Projects that ended, listed after the ones that are on.
LISTED_PAUSED = limits.PROJECT_LIST_PAUSED  # Projects stopped or folded away, listed after the ones on: the newest; folded ones pile up over months.


def butler_only(env, request):
    """A refusal (the answer), or None when the call is the butler's: the lead has its own tools."""
    from covey.app.butler import butler_topics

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
        waiting = project_proposals.waiting(state)  # As the 看板 lists them (app/panels/digest.py projects_view).
    pending = ("；还有 " + str(len(waiting)) + " 个提议等用户定（在看板的专项区）：" + "、".join(
        f"「{cut(record.get('name'), 20)}」（{'、'.join(topic_label(state, topic) or topic[:6] for topic in record.get('topics') or ())}）"
        for record in waiting[:6])) if waiting else ""
    if not live and not ended:
        return reply(True, "还没有专项" + (pending or "。"), count=0, waiting=len(waiting))
    rows, now = [], time.time()
    show_lane = lanes.enabled()
    for record in [*live, *ended]:
        raw_threads = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
        if len(raw_threads) > 12:
            shown_threads = "、".join(topic_label(state, topic) or topic[:6] for topic in raw_threads[-12:])
            threads = f"共 {len(raw_threads)} 个（最近：{shown_threads}）"
        else:
            threads = "、".join(topic_label(state, topic) or topic[:6] for topic in raw_threads) or "还没有话题"
        # 话题优先 on: the project's 进度一行 (app/butler/butler.py project_progress, as the snapshot says it) in place of the lead's last note.
        said = butler.project_progress(state, record, now) if topic_first.enabled() else ""
        note = "" if said else project_facts.lead_note(record)
        rec_lane = projects.effective_lane(record) if (show_lane or projects.lane_of(record)) else ""
        lane_part = f" · {lanes.label(rec_lane)}" if rec_lane else ""
        rows.append(f"{record['id']} · {cut(record.get('name'), 30)} · {FOLDED_WORDS if projects.folded(record) else STATE_WORDS.get(projects.state_of(record), projects.state_of(record))}"
                    f"{lane_part} · 话题 {threads}" + (f" · {said}" if said else f" · 最近：{cut(note, 40)}" if note else ""))
    if unlisted:
        rows.append(f"另有 {unlisted} 个更早停住或收起的专项没列出：project_send 的 pid 写它名字里的几个字也能交给它")
    listed_projects = []
    for record in [*live, *ended]:
        item = {"id": record["id"], "name": record.get("name"), "state": projects.state_of(record)}
        rec_lane = projects.effective_lane(record) if (show_lane or projects.lane_of(record)) else ""
        if rec_lane:
            item["lane"] = rec_lane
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


def lead_target(env, record):
    """(app, context) of the project's lead topic, or None when its topic.json cannot be read or its Harness has no app here.
    ``Topics.target`` gives none for a lead (its Traits row is not a card target), and the lead's topic.json has no root
    message to address it by: the context comes from an alias of the Bridge's own, ``project-lead-<id>``, never a Feishu
    message's id, that belongs to the lead (the way app/butler/butler_tracks.py ``enter`` gets a track's)."""
    from covey.core.topics import load_topic

    state, chat, lead = Path(env.state_dir), str(record.get("chat_id") or ""), str(record.get("lead_topic_id") or "")
    try:
        topic = load_topic(state, lead)
    except (OSError, ValueError):
        return None
    app = env.topics.apps.get(topic.get("harness_id"))
    if app is None or topic.get("chat_id") != chat:
        return None
    alias = projects.LEAD_ALIAS_PREFIX + str(record["id"])
    move_topic_message(state, lead, chat, alias)
    return app, app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": alias})


def lead_prompt(name, text, owner, items=()) -> str:
    """What the lead's model gets when the butler hands it the owner's words (the Bridge's note, the butler's task text, the
    owner's own words quoted) and his files (``items``, by the paths the Bridge saved them at, listed as a message sent to
    it lists them): a turn the owner started, not a wake-up."""
    from covey.app.butler import butler_handoff
    from covey.core.attachments import attachment_block

    parts = [f"{butler_handoff.NOTE} 用户在私聊里对专项「{name}」说了话，由管家转给你；这是用户触发的一轮，不是自动唤醒，你的回复会由 Bridge "
             "发给用户，第一行写结论或去向；只是派活、给话题加话，就一个话题一行（交给谁、做什么、结果回到哪里）。按他的意思调整专项：开话题、给话题加话、记决定或改风格就用 project_* 工具。"
             "原话里如果还有别的事（别的专项、别的话题的），管家另有安排，你只管这个专项里说明的这一件。",
             "管家整理的说明：\n" + text]
    if owner.words or owner.model_words:
        parts.append("\n".join(butler_handoff.quote_lines(owner)))
    if items:
        parts.append("\n".join(attachment_block(items)))
    return "\n\n".join(parts)


def project_send(env, request):
    """Hand the owner's words to a project's lead: a supplement to the turn it is in, else its next turn (message id
    "main-<token>": the owner's, not a wake-up). Once a request."""
    from covey.app.butler import butler_handoff, butler_topics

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
    refused = butler_handoff.message_error(request.args.get("message"), butler_topics._asked_chain(state, request.job_key)) \
        if request.args.get("message") is not None else ""
    if refused:
        return reply(False, refused)
    path, token = butler_opened.record_path(state, request), butler_opened.request_token(request)
    saved = read_object(path)
    if saved.get("answer"):
        return saved["answer"]
    # The same words for the same project again in this turn: handed on once (W2-B).
    return butler_opened.once_a_turn(state, request, "project_send", arg_text(request.args.get("pid")), text,
                                     lambda: _send(env, request, chat, state, text, path, token),
                                     rest={key: value for key, value in request.args.items() if key not in ("pid", "text")})


def _send(env, request, chat, state, text, path, token):
    """project_send's work once its arguments are checked and no same call came first."""
    from covey.app.butler import butler_handoff, butler_topics
    from covey.core.history_storage import append_history, maybe_save_full_text
    from covey.core.jobs import job_key
    from covey.core.steer import SteerRefused, SteerUncertain

    record = find_project(state, chat, request.args.get("pid"))
    if isinstance(record, str):
        return reply(False, record)
    name, lead, mid = cut(record.get("name"), 30) or "专项", record["lead_topic_id"], "main-" + token
    found = lead_target(env, record)
    if found is None:
        return reply(False, f"专项「{name}」的负责人话题读不到，这次没有转。")
    app, ctx = found
    if projects.state_of(record) == projects.DONE:  # His words through the butler: a finished project opens again (the steer below
        from covey.app.project import project_loop  # reaches no owner_turn).
        try:
            projects.update(state, record["id"], project_loop.owner_spoke)
        except (KeyError, ValueError, OSError):
            return reply(False, f"专项「{name}」已收尾，重开没有成功，这次没有转。")
        avatars.reopen_lead(state, str(record.get("chat_id") or chat), record["id"])
    joined, unjoined = take_topics(env, chat, record, request.args.get("topics"))
    chosen_arg = request.args.get("attachments")
    owner, chosen = butler_handoff.chosen(butler_topics._asked_chain(state, request.job_key), request.args.get("message"),
                                          chosen_arg)
    # No ``topic_id``: the readers of main-thread/opened (core/butler_opened.py) take a record with one for a topic the request handed
    # on to, and the lead is not one (it is not relayed, has no T number and no thread of its own).
    # Keep ``origin_message_id`` on the request record so steers (which have no job record of their own) still link back to
    # the owner's Feishu message for edit merging on the web page.
    note = {"request": request.id, "job_key": request.job_key, "chat_id": chat, "lead_topic_id": lead, "project_id": record["id"],
            "at": time.time(), **said_number(request),
            **({"origin_message_id": owner.message_id} if owner.message_id else {})}
    butler_opened.save(path, note)
    # His files go to the lead with his words: it sees them, and by default hands them on to the topics it opens or
    # feeds unless it narrows or suppresses ``attachments``. Those the call names (``attachments``, all by default): one
    # message for two projects, or a project and a topic. A call that names one of the turn's messages (``message``)
    # hands on that message's words and files alone.
    items = butler_handoff.carry(chosen, owner.roots) if chosen else []
    if items and chosen_arg is None:
        items = butler_topics._filter_undelivered(state, (ctx,), items)
    if items and projects.memory_enabled():
        topics_root = (state / "topics").resolve()
        for item in items[:5]:
            try:
                fpath = Path(item.path).resolve()
                if fpath.parent.name == "incoming_media" and topics_root in fpath.parents and fpath.is_file():
                    project_library.add_file(state, record["id"], fpath, name=item.name or fpath.name,
                                             source="owner_file", topic_id=lead)
            except Exception as exc:  # noqa: BLE001 - handoff continues if archival fails
                env.runtime.log(f"project_send library archive failed: {type(exc).__name__}")
    sent = lead_prompt(name, text, owner, items)
    taken = (f"收进专项的话题：{'、'.join(joined)}（不打断它们）。" if joined else "") + (
        f"没收进：{'；'.join(unjoined)}。把这些告诉用户。" if unjoined else "")
    shown = butler_handoff.shown(owner, text, items)
    data = {"project_id": record["id"], "lead_topic_id": lead}
    # The butler's hand-on: the owner's, with his message, when the butler turn answers one of his.
    source = (turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": owner.message_id},
                                via="butler") if owner.message_id else turn_source.stamp(turn_source.RELAY, via="butler"))
    handoff_ref = butler_handoff.make_handoff_ref(
        "project_send", from_room="butler", to_room=f"lead:{record['id']}",
        from_job_key=request.job_key, source_message_id=owner.message_id,
    )
    handoff = butler_handoff.build_handoff(
        "project_send", by="butler", task_text=text, owner=owner, items=items,
        meta={"request_id": request.id, "from_job_key": request.job_key,
              "project_id": str(record["id"]), "source_message_id": owner.message_id,
              **({"handoff_ref": handoff_ref} if handoff_ref else {})},
    )
    handed_target = {"key": lead, "kind": "lead", "number": 0, "title": str(record.get("name") or ""),
                     "project_key": str(record["id"]), "how": butler_opened.SEND}
    job = butler_topics.live_turn(app, ctx, chat)
    if job is not None and app.steering.steer_stage(job) == "paused":
        return done(path, note, reply(False, butler_topics.waiting_line(f"专项「{name}」负责人", job, None), **data,
                                      job_id=job.job_id, waiting=True))
    if job is not None:
        # Its turn never taking them: the lead's next turn, as below (app/steer/steering.py end_unread_steers), addressed
        # by the lead's alias (``lead_target``: its topic.json has no root message).
        again = butler_topics.next_turn(text=shown, prompt=sent, title=name, source=source,
                                        address=projects.LEAD_ALIAS_PREFIX + str(record["id"]), handoff=handoff)
        try:
            saved = app.steering.deliver_steer(ctx, job, sent, mid, shown=shown, requeue=again)
        except SteerUncertain as exc:
            return done(path, note, reply(False, f"补充可能已送到专项「{name}」负责人的任务 #{job.job_id}，送达没有确认（{exc}）；"
                                        "不会重发，别再转一次。", **data, uncertain=True))
        except SteerRefused as exc:  # Nothing was sent (rule 6).
            return done(path, note, reply(False, f"没有送进专项「{name}」负责人正在跑的任务 #{job.job_id}：{exc}。没有发出；"
                                        "等这一轮结束后再转。", **data))
        full_path = maybe_save_full_text(ctx.history_path, mid, shown, sent)
        relayed(state, record["id"], owner, mid, steer=True, items=items, request_file=full_path, log=env.runtime.log)
        butler_handoff.record_source_handoff(state, request.job_key, handoff_ref, target=handed_target)
        # ``job_key``: the running turn that took them, whose topics opened from here on are what came of it (app/web/web_room.py lead_turns).
        return done(path, note, reply(True, f"已转给专项「{name}」的负责人："
                                          f"{butler_topics.steered_words(job, saved)}。{taken}", **data, steered=True,
                                      job_key=job_key(job.message_id, job.job_id)))
    if not (find_job_record(state, mid) or app.runtime.jobs.settling(mid)):
        refused = app.submission.precheck(ctx, chat, mid)
        if refused:
            return done(path, note, reply(False, f"专项「{name}」负责人的下一轮没有提交：{refused}", **data))
        full_path = maybe_save_full_text(ctx.history_path, mid, shown, sent)
        append_history(ctx.history_path, "user", shown,
                       {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
        if app.submission.enqueue_chat_job(ctx, shown, chat, mid, prompt_content=sent, title=name,
                                           **({"source": source} if source else {}), handoff=handoff,
                                           **({"handoff_ref": handoff_ref} if handoff_ref else {})) is None:
            return done(path, note, reply(False, f"专项「{name}」负责人的下一轮没有提交：模型配置无法确认。", **data))
        if source:
            # A turn the butler started for the owner, as a message of his in the lead's topic was (its words are not his:
            # the submission's owner_turn does not run for it): the counts of wake-ups start again, a paused project goes on.
            from covey.app.project import project_loop

            project_loop.owner_turn(state, lead, chat, mid)
        relayed(state, record["id"], owner, mid, steer=False, items=items, request_file=full_path, log=env.runtime.log)
        butler_handoff.record_source_handoff(state, request.job_key, handoff_ref, target=handed_target)
    return done(path, note, reply(True, f"已转给专项「{name}」的负责人：它开了新的一轮，结果会由 Bridge 发给用户。{taken}",
                                **data, steered=False))


def said_number(request) -> dict:
    """{"message": n} for project_send's record when the call named the n-th of its turn's messages (T957) and 话题优先 is on
    (core/topic_first.py, T993): what the lead hands on in that turn quotes that message alone (app/butler/butler_topics.py
    lead_heard). {} otherwise: the record as before."""
    from covey.app.butler.butler_handoff import message_number
    from covey.core import topic_first

    number = message_number(request.args.get("message"))
    return {"message": number} if number is not None and topic_first.enabled() else {}


RELAYED = "relayed"  # The project record's list of the owner's words the butler handed its lead (WAVE12 C2).
RELAYED_KEPT = 20
RELAYED_TEXT = 600
RELAYED_FULL = 1600


def relayed(state_dir, project_id, owner, job_key, *, steer, items=(), request_file="", log=None) -> None:
    """The owner's words and carried attachments of the butler turn ``owner`` handed to the lead, kept on the project record
    (``RELAYED``: message_id, text, full when longer, attachments when any, at, job, steer): read by owner_word_lines,
    triage grounds, and wake-up follow-on dispatches. Nothing without his message (``message_id``). Never raises."""
    from covey.core.attachments import attachment_dicts

    text = owner.words.strip() or owner.model_words.strip()
    empty_forward = bool(owner.attachments) and not items and not text
    if not owner.message_id or not (text or items or empty_forward):
        return
    full = owner.model_words.strip()
    saved_items = attachment_dicts(items) if items else []
    latest_at = max((float(at) for _, at in owner.said if at), default=0.0) or owner.at or time.time()
    row = {"message_id": owner.message_id, "text": cut(text, RELAYED_TEXT), "at": latest_at,
           "job": str(job_key or ""), "steer": bool(steer),
           **({"full": cut(full, RELAYED_FULL)} if full and full != text else {}),
           **({"request_file": str(request_file)} if request_file else {}),
           **({"attachments": saved_items} if saved_items else {}),
           **({"empty_forward": True} if empty_forward else {})}

    def change(record):
        rows = [item for item in record.get(RELAYED) or () if isinstance(item, dict)
                and not (item.get("message_id") == row["message_id"] and str(item.get("job") or "") == row["job"])]
        record[RELAYED] = [*rows, row][-RELAYED_KEPT:]
        record["owner_lead_at"] = time.time()
    try:
        projects.update(Path(state_dir), project_id, change)
    except (KeyError, ValueError, OSError) as exc:
        if log is not None:
            log(f"project relayed words not kept: {type(exc).__name__}")


def take_topics(env, chat, record, raw) -> tuple:
    """project_send's ``topics``: each an ordinary topic of the chat joined to the project as the butler's (app/project/project_members.py
    join_topic, ``by`` "butler": its running turn and the question it waits on are left as they are, the lead gets a ``joined``
    receipt) and its cards marked 已归进 · 移出; ([the T numbers joined], [each one not joined, with why])."""
    from covey.app.project.project_members import join_topic, wanted_topics

    if not raw:
        return [], []
    state = Path(env.state_dir)
    joins, refused = wanted_topics(env, chat, raw)
    joined, unjoined = [], [f"{item['ref']}，{item['why']}" for item in refused]
    for topic in joins:
        label = topic_label(state, topic) or topic[:8]
        try:
            join_topic(state, record["id"], topic, why="用户让管家收进来", by="butler", log=env.runtime.log)
        except (ValueError, KeyError) as exc:
            unjoined.append(f"{label}，{exc}")
            continue
        joined.append(label)
        tidy = getattr(env, "tidy", None)
        if tidy is not None:
            tidy.show_joined(topic, record["id"])
    return joined, unjoined


def projects_tidy(env, request):
    """整理专项 now (app/project/project_tidy.py start), in its own thread: what the butler tells the owner (started, or how far the one
    running has got)."""
    refused = butler_only(env, request)
    if refused is not None:
        return refused
    tidy = getattr(env, "tidy", None)
    if tidy is None or not project_proposals.enabled():
        return reply(False, "整理专项关着：这个部署没开它。")
    scope = " ".join(str(request.args.get("scope") or "").split())[:40]
    words = tidy.start(origin="butler", scope=scope)
    return reply(words == project_proposals.STARTED_WORDS or words.startswith(project_proposals.BUSY_PREFIX), words, scope=scope)


def project_lane(env, request):
    """Switch a project's lane between main (主线) and side (副线); callable by both butler and project lead."""
    from covey.app.butler import butler_topics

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
