"""The butler's tools that change topics (docs/butler.md 开话题、转交、分叉): topic_start, topic_send and
topic_fork, handlers as app/butler_env.py describes them. Only in the owner's private chat.

- ``topic_start`` sends the topic card (cards/topic_card.py) at the chat's top level, opens the topic on it as
  app/forks.py opens a fork on its root, and replaces the card once with the topic's number. A topic that
  starts at once (always, but in a worktree) is bound as a fork is and its first turn is
  submitted; any other waits on its launch card, prefilled from ``origin.launch`` in its topic.json
  (app/launch.py build_launch_card), with the prompt as the waiting turn. A workspace on a device (COVEY_DEVICES=1) is
  checked as 开始任务 checks it before anything is opened (``device_binding``) and runs in 原目录 (with 独立 worktree in the
  settings, its launch card waits for the owner's click).
- ``topic_send`` gives the owner's words to a topic: a supplement to its turn while one runs (app/steering.py
  deliver_steer), else its next turn, headed by the topic's title. A line in the topic's thread says the butler
   passed the owner's words on.

What each topic's model gets is app/butler_handoff.py's: the Bridge's note, the butler's task, the owner's words
from the butler turn's record and its attachments, carried into the topic's incoming_media; its card and
history show the owner's words.
- ``topic_fork`` forks a topic's last finished turn (app/forks.py create_fork) and submits the new topic's first.
- The 派发卡 (``dispatch_card``, COVEY_DISPATCH_CARD=1) is topic_send's alone, in the thread of the owner's question
  (app/dispatch_cards.py created): a topic topic_start or topic_fork opens shows at the top level already, its thread
  under the owner's question or its own card there.

Which Harness, model and budget a new topic gets is app/butler_model_choice.py's (``resolve``, used by ``plan_start``).

Each request runs once (rule 6): core/butler_requests.py claim gives it to one caller, what it did is kept in
main-thread/opened/<request>.json (core/butler_opened.py: ``record_path``, ``save``, ``done``), every send's key and every synthetic message id derive from the request id, and
the same request again gets the saved answer. The handlers hold no lock across a Feishu call (rules 1 and 2) but
the one a card's write needs for its sequence (rule 3).
"""
from __future__ import annotations

import dataclasses
import re
import secrets
import time
from pathlib import Path
from types import SimpleNamespace

from covey.app import dispatch_cards, butler_handoff, repo_peers
from covey.app.forks import FINISHED, fork_token
from covey.app.butler_env import arg_text, reply
from covey.app.butler_model_choice import resolve
from covey.app.launch_models import available_models
from covey.cards.topic_card import topic_card
from covey.app.relay_targets import butler_job_owner_message
from covey.core import criteria, devices, env as cenv, butler, butler_settings, dispatch_records, lead_only, model_health, placement, projects, topic_first
from covey.core.attachments import attachment_block
from covey.feishu.transport import is_ambiguous_failure, last_failure, set_failure
from covey.core.card_sequence import file_card, reserve
from covey.core.harness import backend_capabilities
from covey.core.jobs import find_job_record, topic_job_records
from covey.core.statuses import ENDED, RUNNING
from covey.core.locks import LOCK, topic_lock
from covey.core.butler_opened import by_token, done, record_path, request_token, save
from covey.core.butler import is_butler_topic
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.core.state import read_object, write_json
from covey.core.history_storage import append_history
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import (claim_area_root, load_topic, message_topic, read_topic, remember_topic_message,
                               topic_label, retired_topic, topic_file, topic_files, topic_title, workspace_locked)
from covey.core.workspaces import (RUN_MODES, WorktreeConflictError, add_topic_worktree, load_config,
                                   plan_topic_worktree, remove_topic_worktree, resolve_worktree_base, topic_context,
                                   touch_workspace, worktree_branch_exists)

NO_CHAT = "还不知道主人和机器人的私聊（主人还没在私聊里发过消息），没有执行。"
AUTO_WORKTREE_ENV = "COVEY_AUTO_WORKTREE"
AUTO_WORKTREE_MAX_ENV = "COVEY_AUTO_WORKTREE_MAX"
AUTO_WORKTREE_DEFAULT_MAX = 8
AUTO_WORKTREE_GIT_TIMEOUT = 60


def _auto_worktree_raw() -> str:
    return str(cenv.get(AUTO_WORKTREE_ENV, "") or "").strip()


def _auto_worktree_max() -> int:
    raw = str(cenv.get(AUTO_WORKTREE_MAX_ENV, "") or "").strip()
    if not raw:
        return AUTO_WORKTREE_DEFAULT_MAX
    try:
        value = int(raw)
        return value if value > 0 else AUTO_WORKTREE_DEFAULT_MAX
    except ValueError:
        return AUTO_WORKTREE_DEFAULT_MAX


def _auto_worktree_matches(config: dict, repo_git_dir: str) -> bool:
    """Whether ``COVEY_AUTO_WORKTREE`` enables automatic worktrees for ``repo_git_dir`` (matched by real Git root)."""
    raw = _auto_worktree_raw()
    if not raw or raw.lower() in ("0", "off", "false", "no"):
        return False
    if raw.lower() in ("1", "true", "on", "all", "*"):
        return True
    target = str(Path(repo_git_dir).resolve())
    workspaces = config.get("workspaces") if isinstance(config, dict) else {}
    for token in re.split(r"[\s,，;；]+", raw):
        item = token.strip()
        if not item:
            continue
        candidate = workspaces.get(item, item) if isinstance(workspaces, dict) else item
        if devices.is_device_value(candidate):
            continue
        try:
            resolved = str(Path(candidate).expanduser().resolve())
        except OSError:
            continue
        item_repo, _ = repo_peers.repo_location(resolved)
        if item_repo and str(Path(item_repo).resolve()) == target:
            return True
    return False


def _prepare_auto_worktree(env, request, path, record, plan, config, args) -> tuple[bool, str]:
    """Synchronously create a managed worktree when another active write task occupies the same checkout.

    Runs in ``self.opening`` (serialized, outside ``LOCK``, under ``track_intent``) *before* ``record['plan']`` is
    persisted, so any crash or OSError during isolation never leaves a runnable direct ``plan`` on disk for replay.
    Pre-existing target directories or branches are never deleted on conflict or failure."""
    if (plan.get("worktree") or plan.get("run_mode") != "direct" or plan.get("device")
            or plan.get("worktree_wanted") or not plan.get("start")
            or args.get("readonly") is True or plan.get("read_only") is True):
        return True, ""
    if not _auto_worktree_raw():
        return True, ""
    workdir = str(plan.get("workdir") or "")
    from covey.app.launch import check_execution_target
    try:
        check_execution_target(workdir, plan["harness"], "worktree")
    except ValueError:
        return True, ""
    repo, top = repo_peers.repo_location(workdir)
    if not repo or not top or not _auto_worktree_matches(config, repo):
        return True, ""
    writers = repo_peers.active_checkout_writers(env.state_dir, top)
    if not writers:
        return True, ""

    max_active = _auto_worktree_max()
    active_wts = repo_peers.active_managed_worktrees(env.state_dir, repo)
    if len(active_wts) >= max_active:
        busy_names = "、".join(item["named"] for item in writers[:3])
        return False, (f"工作区「{plan['workspace']}」的原目录正被 {busy_names} 占用，"
                       f"且同仓库已有 {len(active_wts)} 个活跃托管 worktree（上限 {max_active}），"
                       f"已拒绝开新话题（不会回退到被占用的原目录）。请等现有话题收尾后再开。")

    base_ref = arg_text(args.get("base_ref"), 120)
    try:
        base_commit, resolved_ref, dirty_source = resolve_worktree_base(
            Path(top), base_ref, timeout=min(30, AUTO_WORKTREE_GIT_TIMEOUT))
    except ValueError as exc:
        return False, f"工作区「{plan['workspace']}」原目录正被占用，自动创建独立 worktree 准备失败（不会回退原目录）：{exc}"

    wt_plan = None
    conflict_detail = ""
    for _ in range(3):
        try:
            candidate = plan_topic_worktree(
                Path(workdir), request_token(request), base_commit=base_commit, suffix=secrets.token_hex(2))
            cand_dest = Path(candidate["dest"])
            if cand_dest.exists() or cand_dest.is_symlink():
                conflict_detail = f"目标 worktree 目录已存在：{cand_dest}"
                continue
            if worktree_branch_exists(Path(candidate["top"]), candidate["branch"], timeout=min(15, AUTO_WORKTREE_GIT_TIMEOUT)):
                conflict_detail = f"目标 worktree 分支已存在：{candidate['branch']}"
                continue
            wt_plan = candidate
            break
        except ValueError as exc:
            return False, f"工作区「{plan['workspace']}」原目录正被占用，自动创建独立 worktree 准备失败（不会回退原目录）：{exc}"
    if wt_plan is None:
        return False, (f"工作区「{plan['workspace']}」原目录正被占用，自动创建独立 worktree 冲突"
                       f"（已保留既有现场，不会覆盖或回退原目录）：{conflict_detail}")

    # Persist worktree_planned WITHOUT persisting runnable record['plan'] so crashes are tracked as orphans
    # while replays can never fall back to the occupied direct workdir.
    record["worktree_planned"] = wt_plan
    save(path, record)
    dest_path = Path(wt_plan["dest"])
    try:
        wt_dir, wt_branch = add_topic_worktree(wt_plan, timeout=AUTO_WORKTREE_GIT_TIMEOUT)
    except WorktreeConflictError as exc:
        # Target path or branch pre-existed: never delete it and never register it as our orphan.
        record.pop("worktree_planned", None)
        save(path, record)
        return False, (f"工作区「{plan['workspace']}」原目录正被占用，自动创建独立 worktree 冲突"
                       f"（已保留既有现场，不会覆盖或回退原目录）：{exc}")
    except (ValueError, OSError) as exc:
        # Only remove dest/branch confirmed absent right before add_topic_worktree started.
        remove_topic_worktree(wt_plan["top"], wt_plan["dest"], wt_plan["branch"], force=True,
                              remove_dest=True, remove_branch=True, timeout=AUTO_WORKTREE_GIT_TIMEOUT)
        left = dest_path.exists() or dest_path.is_symlink()
        if not left:  # Else keep worktree_planned so daily inventory lists the leftover directory as an orphan.
            record.pop("worktree_planned", None)
        save(path, record)
        cleaned = f"残留目录 {wt_plan['dest']} 未清干净" if left else "已清理残留"
        return False, f"工作区「{plan['workspace']}」原目录正被占用，自动创建独立 worktree 失败（{cleaned}，不会回退原目录）：{exc}"

    plan["workdir"] = str(wt_dir)
    plan["run_mode"] = "worktree"
    plan["start"] = True
    plan["auto_worktree"] = True
    plan["worktree"] = {
        "managed": True,
        "top": wt_plan["top"],
        "dest": wt_plan["dest"],
        "branch": wt_branch,
        "base_commit": base_commit,
        "base_ref": resolved_ref,
        "created_at": round(time.time(), 3),
    }
    if dirty_source:
        plan["dirty_source"] = True
    return True, ""


def lead_of(env, request):
    """The project a lead's call ``request`` is for, as (project id, its name); None when its job is not a project's lead's
    (COVEY_PROJECTS off: never). The lead's topic_start and topic_send open and feed the project's threads."""
    if not projects.enabled():
        return None
    job = find_job_record(Path(env.state_dir), request.job_key) or {}
    topic = str(job.get("topic_id") or "")
    if not topic or not butler.is_lead(topic, job.get("chat_id")):
        return None
    found = projects.topic_project(Path(env.state_dir), topic)
    return (found.id, projects.read_record(Path(env.state_dir), found.id).get("name") or "") if found else None


def link_back(env, request, ctx, topic_id, *, text, after=None) -> str:
    """交回 (T1142): the topic ``topic_id`` this call of the butler's opened or handed work to (``text``: what it was asked)
    answers the topic whose ask the butler's turn answers, when that ask said ``back`` and 协作 is on (app/butler_asks.py
    back_of, app/collab_flow.py hand_back; ``env.collab`` is None with it off). What the call's answer says of it ('' when
    nothing is linked: no such ask, a lead's call, the asking topic itself). ``after``: the topic's latest ended task, which
    does not answer it (the topic's ended tasks now when not given); 0 for a topic just opened."""
    feature = getattr(env, "collab", None)
    if feature is None or lead_of(env, request) is not None:
        return ""
    from covey.app import butler_asks

    back = butler_asks.back_of(env.state_dir, request.job_key)
    if not back or back["topic"] == topic_id:
        return ""
    chat = back["chat"] or env.chat()
    if after is None:
        after = max((int(row.get("job_id") or 0) for row in topic_job_records(Path(env.state_dir), topic_id, chat_id=chat)
                     if row.get("status") in ENDED), default=0)
    root = {"message_id": back["message_id"], "job_key": back["job_key"], "job_id": back["job_id"], "words": back["words"]}
    found = feature.hand_back(ctx, chat, root=root, integrator=back["topic"], helper=topic_id, text=text or back["ask"],
                              after=after)
    label = topic_label(Path(env.state_dir), back["topic"]) or "发起的话题"
    if found.get("refused"):
        return f"没能约好做完交回 {label}（{found['refused']}）：回复里告诉主人结论要到这个话题里看"
    return f"它做完 Bridge 会把结论交回 {label}，{label} 接着合起来交给主人，你不用转述、不用等"


def joined(text, more) -> str:
    """``text`` (a call's answer) with ``more`` after it as a sentence of its own ('' adds nothing)."""
    return f"{text.rstrip('。')}。{more}。" if more else text


def dispatch_card(env, request, topic_id, **how):
    """The 派发卡 of the work topic_send ``request`` handed to the topic ``topic_id`` that was there (app/dispatch_cards.py:
    a reply in the thread of the owner's question), only with COVEY_DISPATCH_CARD=1: without it nothing is called and the
    topic's own cards are all there is. None for a project's lead's call: the project's card is the one (phase 2's P2-4).
    topic_start and topic_fork call none: the topic they open hangs its thread under the owner's question, or has its own
    card at the chat's top level (a second topic of the question, a question not known), and a 派发卡 said the same again."""
    if placement.feishu_quiet():
        return
    if dispatch_cards.enabled() and lead_of(env, request) is None:
        token = dispatch_cards.created(env, request, topic_id, request.job_key, token=request_token(request), **how)
        if token and getattr(env, "projects", None) is not None and projects.enabled():
            env.projects.consider(token)  # A quick job that is a long one becomes a project (app/projects.py).


def project_hint(request) -> dict:
    """{"project": True} when the butler called topic_send with ``project`` (this is a long job) and COVEY_PROJECTS is on: the 派发卡's
    record keeps it for the upgrade (app/dispatch_cards.py created)."""
    return {"project": True} if projects.enabled() and request.args.get("project") is True else {}


def find_topic(env, chat, name):
    """(app, context, topic.json) of the owner's topic ``name`` (T12, 412 or its id); a str saying why not."""
    found = topic_ref(env, chat, name)
    return found if isinstance(found, str) else found[1]


_numbered = {}  # (state dir, chat, T number) -> topic id: a topic's number never changes once given (numbered_topic).


def numbered_topic(state_dir, chat, number) -> str:
    """The topic id of T``number`` in ``chat``, '' when there is none. One look at every topic.json fills the index for all
    of them (T1037: a lead's project_checklist naming 43 topics read the 1100 topic.json files once a topic, 836 s on the
    network disk, while every other call to the Bridge's tools waited); a later name is one read of its topic.json, to
    make sure it is still that topic, and a number not in the index looks again (a new topic)."""
    key = (str(state_dir), str(chat or ""), int(number))
    known = _numbered.get(key)
    if known and read_object(topic_file(Path(state_dir), known)).get("topic_number") == key[2]:
        return known
    for path in topic_files(state_dir):
        data = read_object(path)
        seen, topic = data.get("topic_number"), data.get("topic_id") or path.parent.name
        if type(seen) is int and isinstance(topic, str) and topic:
            _numbered[(key[0], str(data.get("chat_id") or ""), seen)] = topic
    return _numbered.get(key, "")


def topic_ref(env, chat, name):
    """(topic id, (app, context, topic.json)) of the owner's topic ``name`` as ``find_topic`` finds it; a str saying why not."""
    text = arg_text(name)
    found = None
    number = re.fullmatch(r"[Tt]?(\d+)", text)
    if number:
        found = numbered_topic(env.state_dir, chat, int(number.group(1))) or None
    elif re.fullmatch("[0-9a-f]{16,128}", text):
        found = text
    if not found:
        return f"没有找到话题 {text or '（空）'}：用 topics_list 查 T 号。"
    if is_butler_topic(found, chat):
        return "这是管家自己，不是一个话题。"
    if retired_topic(Path(env.state_dir), found):
        return (f"{text} 是已下线的前台话题（11-07 的旧布局），不再接新消息，也不能分叉：这件事你自己在这一轮里做，"
                "或者用 topic_start 开一个新话题。")
    target = env.topics.target(Path(env.state_dir), found, chat)
    if target is None:
        return f"话题 {text} 不在主人私聊里，或者它用的 Harness 本机器人没有启用。"
    if target[2].get("proxy"):
        return f"{text} 是代答话题，管家不往里转话。"
    return found, target


def composed(text, note):
    """What a topic waiting on its question takes as a message written in it: the butler's words, and its note
    on its own line (a next turn or a supplement gets butler_handoff.handoff_prompt instead)."""
    return text + (f"\n（管家：{note}）" if note else "")


def media_dir(ctx) -> Path:
    """The topic's incoming_media, where a message's attachments are saved (app/app.py) and its model reads them."""
    return ctx.history_path.parent / "incoming_media"


def _is_scheduled(request, args=None) -> bool:
    """Whether ``request`` is an internal Bridge scheduled-topic request (app/scheduled_topics.py)."""
    raw = args if isinstance(args, dict) else getattr(request, "args", None)
    return (isinstance(raw, dict) and raw.get("_scheduled") is True
            and not getattr(request, "job_key", "") and str(getattr(request, "id", "") or "").startswith("sched-"))


def handed(env, request, ctx):
    """(the owner's message the request's butler turn answers, the attachments of it the call hands ``ctx``'s
    topic, carried into its incoming_media). A project's lead's call hands on its own words (Asked with ``lead``; nothing
    said, but with 话题优先 on what the owner said in the lead's turn he is in, quoted after its task: ``lead_heard``) and
    the files of its turn it names (``attachments``), none unnamed."""
    if _is_scheduled(request):
        pid = arg_text(request.args.get("_project_id")) if projects.enabled() else ""
        if pid:
            return butler_handoff.Asked(lead=arg_text(request.args.get("_project_name")) or "专项"), []
        return butler_handoff.Asked(), []
    lead = lead_of(env, request)
    if lead is not None:
        chosen = request.args.get("attachments")
        heard = lead_heard(env.state_dir, request.job_key) if topic_first.enabled() else butler_handoff.Asked()
        said = {"said": heard.said, "full": heard.full} if heard.said else {}
        if not chosen or chosen == "none":
            return butler_handoff.Asked(lead=lead[1] or "专项", **said), []
        turn = butler_handoff.asked(env.state_dir, request.job_key)
        owner = butler_handoff.Asked(attachments=turn.attachments, roots=turn.roots, lead=lead[1] or "专项", **said)
        items = butler_handoff.picked(owner.attachments, chosen)
        return owner, butler_handoff.carry(items, media_dir(ctx), owner.roots) if items else []
    owner = butler_handoff.asked(env.state_dir, request.job_key)
    owner, items = butler_handoff.chosen(owner, request.args.get("message"), request.args.get("attachments"))
    return owner, butler_handoff.carry(items, media_dir(ctx), owner.roots) if items else []


def _lead_heard(state_dir, job_key) -> butler_handoff.Asked:
    """Raw owner words of the lead's turn ``job_key`` before stripping lead-only Bridge lines."""
    from covey.app import relay_targets
    from covey.core.jobs import job_key as key_of

    Asked, asked = butler_handoff.Asked, butler_handoff.asked
    lead_record = find_job_record(Path(state_dir), str(job_key or ""))
    if not lead_record:
        return Asked()
    first, job_id = relay_targets._origin_job(state_dir, lead_record)
    origin_key = key_of(first, job_id)
    record = find_job_record(Path(state_dir), origin_key) or lead_record
    if projects.is_wake(lead_record.get("message_id")) or projects.is_wake(first):
        return start_words(state_dir, record)
    if first.startswith(relay_targets.PREFIX):
        opened = by_token(state_dir, first[len(relay_targets.PREFIX):])
        butler_key = str(opened.get("job_key") or "")
        owner = asked(state_dir, butler_key) if butler_key else Asked()
        if not owner.message_id:
            return Asked()
        number = butler_handoff.message_number(opened.get("message"))
        return _spoken(owner.only(number) if number is not None else owner)
    if first.startswith(("om_", "web-", placement.CONTINUATION)):
        return _spoken(asked(state_dir, origin_key if record is not lead_record else job_key))
    return Asked()


def lead_heard(state_dir, job_key) -> butler_handoff.Asked:
    """What the owner said in the lead's turn ``job_key`` when he is in it, for its hand-ons to quote (话题优先).
    Each message is quoted without the Bridge's lines written for the lead alone (core/lead_only.py: an approval to pass,
    a checklist ref to write after an answer); a message left with nothing is left out."""
    heard = _lead_heard(state_dir, str(job_key or ""))
    full = heard.full if len(heard.full) == len(heard.said) else tuple(words for words, _ in heard.said)
    said, kept = [], []
    for (words, at), whole in zip(heard.said, full):
        words, whole = lead_only.without(words), lead_only.without(whole)
        if words.strip() or whole.strip():
            said.append((words, at))
            kept.append(whole)
    if tuple(said) == heard.said and tuple(kept) == full:
        return heard
    return dataclasses.replace(heard, said=tuple(said), full=tuple(kept)) if said else butler_handoff.Asked()


def start_words(state_dir, job) -> butler_handoff.Asked:
    """话题优先: the owner's words of the butler's turn that opened the project whose lead's first turn ``job`` is."""
    if not isinstance(job, dict):
        return butler_handoff.Asked()
    try:
        found = projects.topic_project(state_dir, str(job.get("topic_id") or ""))
        record = projects.read_record(state_dir, found.id) if found is not None else {}
    except (KeyError, OSError, ValueError):
        return butler_handoff.Asked()
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    if origin.get("kind") != "direct" or str(job.get("message_id") or "") != projects.wake_id(found.id, 1):
        return butler_handoff.Asked()
    key = str(origin.get("job_key") or "")
    return _spoken(butler_handoff.asked(state_dir, key)) if key else butler_handoff.Asked()


def handover_words(text) -> str:
    """The owner's words of a 话题转交管家 message: his message whole when it is there, else what follows 说：."""
    lines = str(text or "").split("\n")
    if not lines or not lines[0].startswith("↪ ") or "转给管家" not in lines[0]:
        return text
    for at, line in enumerate(lines):
        if line.startswith("主人在 ") and "的原话全文" in line:
            return "\n".join(line[2:] if line.startswith("> ") else line for line in lines[at + 1:]).strip()
    said = [line.split("说：", 1)[1] for line in lines[1:2] if line.startswith("你在 ") and "说：" in line]
    return "\n".join(said).strip()


def _spoken(owner) -> butler_handoff.Asked:
    """``owner``'s words for a lead's hand-on to quote."""
    Asked, NOTE = butler_handoff.Asked, butler_handoff.NOTE
    full = owner.full if len(owner.full) == len(owner.said) else tuple(words for words, _ in owner.said)
    said, kept = [], []
    for (words, at), whole in zip(owner.said, full):
        if str(words).startswith(NOTE) or str(whole).startswith(NOTE):
            words = whole = butler_handoff.quoted_words(whole or words)
            if not words:
                continue
        words, whole = handover_words(words), handover_words(whole)
        said.append((words, at))
        kept.append(whole)
    found = Asked(said=tuple(said), full=tuple(kept))
    return found if found.words.strip() else Asked()


# topic_start ---------------------------------------------------------------------------------------------------

# 敏感词脱敏 on a Harness that cannot redact (T647 P0-8, the owner: 先问): topic_start opens nothing and says why, never a
# topic that sends the terms out as they are without the owner's word (``redaction_refusal``).
REDACTION_ASK = ("没有开话题：新话题默认开着敏感词脱敏，{name} 不能脱敏，开了会把原文发给模型服务。先问主人（不要替主人定）：{choice}"
                 "（主人明确同意后，再调一次并带 redaction=false）。")
ASK_CHOICE = "换能脱敏的 {titles}（harness 填 {names}），还是这个话题不脱敏"
ASK_NONE = "这台机器没有能脱敏的 Harness，这个话题只能不脱敏"
REDACTION_CANNOT = "没有开话题：{name} 不能脱敏。{way}不脱敏就去掉 redaction=true 再调一次。"
CANNOT_WAY = "要脱敏就换能脱敏的 {titles}（harness 填 {names}）；"
CANNOT_NONE = "这台机器也没有能脱敏的 Harness；"


def redaction_refusal(env, name, title, asked) -> str:
    """Why topic_start opens nothing for a topic that would redact on ``name`` (its title ``title``), which cannot: the
    settings' default (``asked`` False: ask the owner first, REDACTION_ASK) or the call's redaction=true (REDACTION_CANNOT);
    the Harnesses of this Bridge that can redact named as the way out."""
    able = [(app_name, app.spec.title) for app_name, app in env.topics.apps.items()
            if app_name != name and backend_capabilities(app.backend, app.harness.context).redaction]
    names = {"titles": "、".join(t for _, t in able), "names": " 或 ".join(n for n, _ in able)}
    if asked:
        return REDACTION_CANNOT.format(name=title, way=CANNOT_WAY.format(**names) if able else CANNOT_NONE)
    return REDACTION_ASK.format(name=title, choice=ASK_CHOICE.format(**names) if able else ASK_NONE)


# A workspace on a device (``gpu1:/home/me/proj``, COVEY_DEVICES=1, docs/configuration.md 多设备): checked as the launch card
# checks one (app/launch_submit.py) before anything is opened, so a device that cannot take the topic opens none
# (``device_binding``). With the switch off such a workspace (only a device's is written ``alias:path``) opens nothing
# either, instead of a topic on a path of this machine that is not there (DEVICE_SWITCH_OFF).
DEVICE_SWITCH_OFF = ("没有开话题：工作区「{workspace}」是设备 {alias} 上的目录（{value}），这个 Bridge 没开多设备（COVEY_DEVICES），"
                     "用不了；换个工作区，或请主人打开多设备。")
DEVICE_UNKNOWN = ("没有开话题：工作区「{workspace}」在设备 {alias} 上，devices.json 里没有这台设备；换个工作区，"
                  "或请主人先把设备写进 devices.json。")
DEVICE_CONFIG = "没有开话题：devices.json 读不通，设备上的工作区现在用不了（{error}）；换个工作区，或请主人修好 devices.json。"
DEVICE_SPACE = "没有开话题：设备 {alias} 不允许在这个聊天里用（devices.json 的 spaces）；换个工作区。"
DEVICE_HARNESS = "没有开话题：设备 {alias} 只声明了 {declared}（devices.json 的 harnesses），没有 {title}；{way}"
DEVICE_HARNESS_WAY = "换它声明的 Harness 再调一次（harness 填 {names}），或换个工作区。"
DEVICE_HARNESS_NONE = "它声明的 Harness 本机器人都没有启用，换个工作区。"
DEVICE_DIRECTORY = "没有开话题：{why}；{way}"
DEVICE_OFFLINE_WAY = "设备连上后再开，或换个工作区。"
DEVICE_MISSING_WAY = "换个工作区，或请主人确认这个目录。"
# 敏感词脱敏 is done on this machine (core/harness.py DEVICE_OFF; app/runs.py refuses a device's turn that would redact).
DEVICE_REDACTION = ("没有开话题：工作区「{workspace}」在设备 {alias} 上，设备上的话题不能脱敏（敏感词只在 Bridge 本机替换），"
                    "而新话题默认开着脱敏。先问主人（不要替主人定）：换个本机的工作区，还是这个话题不脱敏"
                    "（主人明确同意后，再调一次并带 redaction=false）。")
DEVICE_REDACTION_CANNOT = "没有开话题：设备 {alias} 上的话题不能脱敏。要脱敏就换个本机的工作区；不脱敏就去掉 redaction=true 再调一次。"


def device_binding(env, workspace, value, harness, title):
    """(``devices.Binding``, ``devices.Device``) of the device workspace ``workspace`` (its listed value ``value``) for a
    topic on the Harness ``harness`` (shown as ``title``), checked as 开始任务 checks it: the device listed in devices.json,
    allowed in this chat (app/access.py allows_device, rule 11), declaring the Harness, and its directory there (one shim
    ``stat`` within 5 seconds, core/devices.py check_dir; no lock is held). A str saying why not."""
    try:
        binding = devices.bind_workdir(Path(env.state_dir), value)
        device = devices.current().device(binding.device)
    except devices.UnknownDevice:
        return DEVICE_UNKNOWN.format(workspace=workspace, alias=str(value).split(":", 1)[0])
    except devices.DeviceConfigError as exc:
        return DEVICE_CONFIG.format(error=" ".join(str(exc).split())[:160])
    alias = binding.device
    if not env.runtime.access.allows_device(env.chat(), device):
        return DEVICE_SPACE.format(alias=alias)
    if harness not in device.harnesses:
        apps = env.topics.apps
        usable = [name for name in device.harnesses if name in apps]
        way = DEVICE_HARNESS_WAY.format(names=" 或 ".join(usable)) if usable else DEVICE_HARNESS_NONE
        declared = " / ".join(apps[name].spec.title if name in apps else name for name in device.harnesses)
        return DEVICE_HARNESS.format(alias=alias, declared=declared, title=title, way=way)
    found, why = devices.check_dir(Path(env.state_dir), alias, binding.remote_workdir)
    if found != "ok":
        return DEVICE_DIRECTORY.format(why=why, way=DEVICE_OFFLINE_WAY if found == "offline" else DEVICE_MISSING_WAY)
    return binding, device


def plan_start(env, args, settings, *, ask=False, probe=None):
    """What topic_start opens: the Harness, model and budget as ``resolve`` finds them; the settings' workspace
    (a workspace there is always the one), else the call's; the settings' run mode and redaction, the call's
    ``redaction`` (true or false) in place of the latter. A str saying why not. ``ask`` (topic_start's): a topic that
    would redact on a Harness that cannot is refused (``redaction_refusal``) instead of opened without; a call that says
    redaction=false, after the owner agreed, opens it so.

    A workspace on a device (``device_binding``) gives the plan its stored value as ``workdir`` (``gpu1:/home/me/proj``,
    never a path resolved here), ``device`` and ``device_title``; it runs in 原目录, the only run mode a device has, and a
    run mode of 独立 worktree in the settings is kept as ``worktree_wanted`` (topic_start leaves the start to the owner's
    click on the launch card then). It never redacts: a topic that would is refused as above, in a device's words. With
    多设备 off, a workspace written ``alias:path`` is refused (DEVICE_SWITCH_OFF), never resolved as a path here."""
    defaults = settings.topic_defaults
    if probe is None:
        probe = bool(ask) and getattr(env, "profile", "") != "test-bot"
    found = resolve(env.topics, env.state_dir, env.chat(), defaults, args, probe=bool(probe))
    if isinstance(found, str):
        return found
    app, base = found["app"], found["base"]
    config = load_config(Path(env.state_dir), base.default_workdir)
    scheduled = args.get("_scheduled") is True
    # Ignore a stale topic_defaults.workspace that was later removed from workspace-config.json.
    # Priority: explicit arg (or inherited project workspace) > global topic_defaults.workspace > config default.
    default_ws = defaults.workspace if defaults.workspace in config["workspaces"] else ""
    explicit_ws = arg_text(args.get("workspace"))
    workspace = explicit_ws or default_ws or config["default"]
    if workspace not in config["workspaces"]:
        return f"没有登记工作区「{workspace}」，可选：{'、'.join(config['workspaces'])}。"
    value, binding, device = config["workspaces"][workspace], None, None
    if devices.is_device_value(value):
        checked = device_binding(env, workspace, value, found["harness"], app.spec.title)
        if isinstance(checked, str):
            return checked
        binding, device = checked
    elif devices.device_shaped(value):
        return DEVICE_SWITCH_OFF.format(workspace=workspace, alias=str(value).split(":", 1)[0], value=value)
    asked = args.get("redaction") if isinstance(args.get("redaction"), bool) else None
    wanted = defaults.redaction if asked is None else asked
    redacts = backend_capabilities(app.backend, devices.with_binding(base, binding) if binding else base).redaction
    if ask and wanted and not redacts:
        if binding is not None:
            words = DEVICE_REDACTION_CANNOT if asked is True else DEVICE_REDACTION
            return words.format(workspace=workspace, alias=binding.device)
        return redaction_refusal(env, found["harness"], app.spec.title, asked is True)
    if scheduled:
        asked_mode = arg_text(args.get("run_mode"))
        run_mode = asked_mode if asked_mode in RUN_MODES else "direct"
    else:
        run_mode = defaults.run_mode if defaults.run_mode in RUN_MODES else "direct"
    workdir = binding.value if binding else str(Path(value).expanduser().resolve())
    effective_run_mode = "direct" if binding else run_mode
    if binding is None:
        from covey.app.launch import check_execution_target
        try:
            check_execution_target(workdir, found["harness"], effective_run_mode)
        except ValueError as exc:
            return str(exc)
    plan = {"harness": found["harness"], "model": found["model"], "model_key": found["model_key"],
            "effort": found["effort"], "work_mode": getattr(base, "work_mode", "") or "", "workspace": workspace,
            "workdir": workdir, "run_mode": effective_run_mode, "redaction": bool(wanted and redacts)}
    if found.get("fallback_from"):
        plan["fallback_from"] = found["fallback_from"]
    if binding is not None:
        plan.update(device=binding.device, device_title=device.title)
        if run_mode == "worktree":
            plan["worktree_wanted"] = True
    return plan


def config_line(env, plan):
    """The topic card's configuration: Harness · 模型 · 思考预算 · 工作区 (· 设备) · 运行方式 (· 脱敏); 设备 the title of the
    device a workspace there is on, as the launch card names it."""
    app = env.topics.apps[plan["harness"]]
    model = app.cards.model_label(app.harness.context, plan["model"]) if plan["model"] else ""
    model = model.split(" · ", 1)[-1] if model else (plan["model"] or "默认模型")
    return (app.spec.title, model, "思考预算 " + (plan["effort"] or unnamed_budget(env, app, plan)),
            "工作区 " + plan["workspace"],
            *(["设备 " + plan["device_title"]] if plan.get("device_title") else []),
            RUN_MODES[plan["run_mode"]], *(["脱敏"] if plan["redaction"] else []))


def unnamed_budget(env, app, plan):
    """How the topic card names a budget ``plan`` leaves '': 模型自动管理 for a model without levels (resolve names
    every other one, T718), else 模型默认 (a model not on the menu now)."""
    entry = available_models(env.topics, app.harness.context).get(f"{plan['harness']}:{plan['model']}")
    return "模型自动管理" if entry is not None and not entry.get("levels") else "模型默认"


def launch_draft(plan):
    """The launch card's prefill (app/preselection.py launch_selection's ``draft``)."""
    return {"model": plan["model_key"] or f"{plan['harness']}:{plan['model']}", "effort": plan["effort"],
            "work_mode": plan["work_mode"], "workspace": plan["workspace"], "run_mode": plan["run_mode"],
            "redaction": "on" if plan["redaction"] else "off"}


def topic_start(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, NO_CHAT)
    args = request.args
    title, prompt, why = arg_text(args.get("title"), 40), arg_text(args.get("prompt")), arg_text(args.get("why"), 200)
    if not title or not prompt:
        return reply(False, "title 和 prompt 都不能为空。")
    if butler_handoff.choice_error(args.get("attachments")):
        return reply(False, butler_handoff.choice_error(args.get("attachments")))
    if lead_of(env, request) is None:
        msg_err = butler_handoff.message_error(args.get("message"), butler_handoff.asked(env.state_dir, request.job_key))
        if msg_err:
            return reply(False, msg_err)
    if args.get("project") is True and getattr(env, "projects", None) is not None and projects.enabled() and lead_of(env, request) is None:
        return env.projects.start(request, args)  # 直接开专项: a project, not a topic (COVEY_PROJECTS=1; the butler's call alone).
    if "coordinate" in args:
        return reply(False, "幕僚长由管家用 project=true 单独开专项，不能作为普通话题派出。")
    path = record_path(env.state_dir, request)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]  # The same request: the same topic, nothing sent again.
    from covey.core import run_dir
    try:
        start_intent = run_dir.begin_inflight_intent(
            Path(env.state_dir), kind="topic_start", key=str(request.id),
            detail=f"topic_start {title[:24]}",
            shutdown=getattr(getattr(env, "runtime", None), "shutdown", None),
        )
    except run_dir.UncertainIntentError as exc:
        return reply(False, f"开话题「{title}」的上一条请求结果不确定（{exc}），不会重复开。", uncertain=True)
    if start_intent is None:
        return reply(False, "服务正在自动重启恢复，请几秒后再开话题。")
    try:
        with run_dir.track_intent(start_intent):
            if not record.get("plan"):
                settings = butler_settings.load(env.state_dir)
                plan = plan_start(env, args, settings, ask=True)
                if isinstance(plan, str):
                    start_intent.abort()
                    return reply(False, plan)
                # A worktree takes minutes to check out; the launch card creates it and survives a restart. A device's workspace
                # runs in 原目录 only: with 独立 worktree in the settings the owner's click on the launch card starts it there.
                plan["start"] = plan["run_mode"] == "direct" and not plan.get("worktree_wanted")
                # No read-only first turn any more (T956); a plan saved with ``read_only`` by an older release keeps it.
                record = {**record, "request": request.id, "job_key": request.job_key, "chat_id": chat, "title": title,
                          "why": why, "at": record.get("at") or time.time(), "sequence": record.get("sequence") or 0}
                if _auto_worktree_raw():
                    app_for_cfg = env.topics.apps.get(plan["harness"])
                    fallback_dir = (getattr(getattr(getattr(app_for_cfg, "harness", None), "context", None),
                                            "default_workdir", None) or Path(env.state_dir))
                    ws_cfg = load_config(Path(env.state_dir), fallback_dir)
                    wt_ok, wt_err = _prepare_auto_worktree(env, request, path, record, plan, ws_cfg, args)
                    if not wt_ok:
                        start_intent.abort()
                        return reply(False, wt_err)
                # Persist runnable plan only after isolation preparation succeeds (or is confirmed unnecessary).
                record["plan"] = plan
                save(path, record)
            elif (not record.get("root_message_id") and not record.get("topic_id")
                  and _auto_worktree_raw() and isinstance(record.get("plan"), dict)
                  and record["plan"].get("run_mode") == "direct" and record["plan"].get("start")):
                # Defense-in-depth for any legacy/incomplete pre-card record replayed before opening.
                plan = record["plan"]
                app_for_cfg = env.topics.apps.get(plan["harness"])
                fallback_dir = (getattr(getattr(getattr(app_for_cfg, "harness", None), "context", None),
                                        "default_workdir", None) or Path(env.state_dir))
                ws_cfg = load_config(Path(env.state_dir), fallback_dir)
                wt_ok, wt_err = _prepare_auto_worktree(env, request, path, record, plan, ws_cfg, args)
                if not wt_ok:
                    record.pop("plan", None)
                    save(path, record)
                    start_intent.abort()
                    return reply(False, wt_err)
                save(path, record)
            answer = _open(env, request, path, record, chat, prompt, args, intent=start_intent)
            if not start_intent.settled:
                start_intent.commit()
            return answer
    except BaseException as exc:
        if not start_intent.settled:
            if start_intent.io_started:
                start_intent.mark_uncertain(reason=type(exc).__name__)
            else:
                start_intent.abort()
        raise


def _open(env, request, path, record, chat, prompt, args, *, intent=None):
    """topic_start's steps, each kept in the request's record so a second try does the same: where the topic goes
    (``_place``), its root message (``send_root``), its topic.json (``bind_topic``), its first turn (``_enqueue``)."""
    plan, token, title = record["plan"], request_token(request), record["title"]
    app = env.topics.apps.get(plan["harness"])
    if app is None:
        return reply(False, f"本机器人没有启用 {plan['harness']}。")
    config = config_line(env, plan)
    _place(env, request, path, record, chat, token)
    if intent is not None:
        intent.mark_io_started()
    set_failure(None)
    if not send_root(env, path, record, chat, title, config, token):
        failure = last_failure()
        if is_ambiguous_failure(failure):
            if intent is not None:
                intent.mark_uncertain(reason=getattr(failure, "category", "") or "ambiguous_topic_root")
            return reply(False, "话题卡发送结果未确认，不会自动重试；请先查看群聊确认是否已建出。", uncertain=True)
        if intent is not None:
            intent.abort()
        return reply(False, "话题卡没有发出去，没有开话题；可以稍后再开。")
    root = record["root_message_id"]
    event = {"chat_id": chat, "message_id": root, "root_id": root}
    label = bind_topic(env, app, request, path, record, args, event, config)
    council_spec = args.get("council")
    council_deferred = False
    if isinstance(council_spec, dict):
        c_prompt = str(council_spec.get("prompt") or council_spec.get("text") or prompt).strip()
        ctx = app.submission.event_context(app.harness.context, event)
        owner, items = handed(env, request, ctx)
        handoff_parts: list[str] = []
        owner_words = owner.model_words.strip() if owner is not None else ""
        if owner_words and owner_words != c_prompt:
            handoff_parts.append(f"【主人原话】\n{owner_words}")
        att_lines = butler_handoff.attachment_block(items) if items else []
        att_block = "\n".join(att_lines).strip() if isinstance(att_lines, list) else str(att_lines or "").strip()
        if att_block:
            handoff_parts.append(att_block)
        c_payload: dict = {
            "text": c_prompt,
            "angle": str(council_spec.get("angle") or "balanced").strip() or "balanced",
        }
        if handoff_parts:
            c_payload["handoff_context"] = "\n\n".join(handoff_parts)
        if isinstance(council_spec.get("models"), list):
            c_payload["models"] = council_spec["models"]
        if isinstance(council_spec.get("mode"), str) and council_spec["mode"].strip():
            c_payload["mode"] = council_spec["mode"].strip()
        if isinstance(council_spec.get("preset"), str) and council_spec["preset"].strip():
            c_payload["preset"] = council_spec["preset"].strip()
        if isinstance(council_spec.get("focus_points"), list):
            c_payload["focus_points"] = council_spec["focus_points"]
        if isinstance(council_spec.get("tiebreakers"), list):
            c_payload["tiebreakers"] = council_spec["tiebreakers"]
        if isinstance(council_spec.get("context_file"), str) and council_spec["context_file"].strip():
            c_payload["context_file"] = council_spec["context_file"].strip()
        if "rounds" in council_spec:
            c_payload["rounds"] = council_spec["rounds"]
        if isinstance(council_spec.get("decide_policy"), str) and council_spec["decide_policy"].strip():
            c_payload["decide_policy"] = council_spec["decide_policy"].strip()
        if isinstance(council_spec.get("auto_decide"), bool):
            c_payload["auto_decide"] = council_spec["auto_decide"]
        if plan.get("start"):
            import importlib

            start_council_fn = getattr(env, "council_start", None)
            if not callable(start_council_fn):
                start_council_fn = importlib.import_module("covey.app.model_council").start_council
            workdir = Path(plan["workdir"]) if plan.get("workdir") else None
            touch = getattr(env, "web_touch", None)
            on_update = (lambda: touch(record["topic_id"])) if callable(touch) else None
            try:
                receipt = start_council_fn(
                    env,
                    app,
                    env.state_dir,
                    chat,
                    record["topic_id"],
                    f"butler-{request.id[:12]}",
                    c_payload,
                    topic_title=title,
                    workdir=workdir,
                    message_id_override=f"cp-bt-{request.id[:12]}",
                    council_id_override=f"mc-bt-{request.id[:12]}",
                    tolerate_unavailable=True,
                    skip_history_user=False,
                    default_preset="debate",
                    on_update=on_update,
                )
            except ValueError as exc:
                return reply(False, f"{label or '话题'}已开，但讨论室未能拉起：{exc}",
                             topic_id=record["topic_id"], label=label, root_message_id=root, started=False)
            named = f"{label}「{title}」" if label else f"「{title}」"
            text = joined(
                f"已开 {named} 并直接拉起讨论室：{receipt}",
                link_back(env, request, app.harness.context, record["topic_id"], text=c_prompt, after=0),
            )
            return done(path, record, reply(True, text, topic_id=record["topic_id"], label=label, root_message_id=root, started=True))
        # plan["start"] == False (e.g. run_mode="worktree" or worktree_wanted): preserve the launch draft and
        # persist the council spec into topic.json's origin.launch so confirming the launch card starts the council
        # inside the confirmed workspace / newly created worktree instead of locking the original repository.
        council_launch = {
            "op_id": f"butler-{request.id[:12]}",
            "message_id_override": f"cp-bt-{request.id[:12]}",
            "council_id_override": f"mc-bt-{request.id[:12]}",
            "placeholder_message_id": "main-" + token,
            "topic_title": title,
            "payload": c_payload,
        }
        with topic_lock(ctx), LOCK:
            tdata = read_topic(ctx)
            origin = tdata.get("origin") if isinstance(tdata.get("origin"), dict) else {}
            draft = origin.get("launch") if isinstance(origin.get("launch"), dict) else launch_draft(plan)
            draft["council"] = council_launch
            origin["launch"] = draft
            tdata["origin"] = origin
            write_json(ctx.history_path.parent / "topic.json", tdata, ensure_ascii=False, indent=2)
        council_deferred = True
        prompt = c_prompt
    failed = _enqueue(env, app, request, record, chat, prompt, event, token, label)
    if failed:
        return reply(False, f"{label or '话题'}已开，但第一轮没有提交：模型配置无法确认（见话题里的说明）。",
                     topic_id=record["topic_id"], label=label, root_message_id=root, started=False)
    named = f"{label}「{title}」" if label else f"「{title}」"
    where = ("，话题串挂在主人这条提问下面" if record.get("area_root")
             else "，话题串的根是顶层一张小卡（主人这条提问下面已经有一个话题串）" if record.get("area_taken") else "")
    twins = repo_peers.duplicates(env.state_dir, record["topic_id"], plan.get("workdir"), title)
    on = f"，在设备 {plan['device_title']} 上" if plan.get("device_title") else ""
    text = (f"已开 {named}：直接开工{on}{where}" if plan["start"]
            else f"已开 {named}：启动卡在话题里，等主人点开始{on}{where}"
            + ("（运行方式是独立 worktree，由启动卡创建）" if plan["run_mode"] == "worktree" else "")
            + ("（设备上的工作区只能用原目录运行，设置里的独立 worktree 用不了，启动卡预选了原目录）"
               if plan.get("worktree_wanted") else "")
            + ("（确认启动后将自动拉起多模型讨论室）" if council_deferred else ""))
    if plan.get("auto_worktree") and isinstance(plan.get("worktree"), dict):
        wt = plan["worktree"]
        short_base = str(wt.get("base_commit") or "")[:8]
        ref_label = wt.get("base_ref") or short_base or "主干"
        text += f"（同目录有并发写任务，已自动建独立 worktree：分支 {wt.get('branch')}，基于 {ref_label}）"
        if plan.get("dirty_source"):
            text += "。注意：源目录存在未提交改动，未带入该 worktree"
    text += f"。可能重复：{'、'.join(twins)} 也在同一个仓库做相近的事（照开，没拦）" if twins else ""
    fb = plan.get("fallback_from")
    if isinstance(fb, dict) and fb.get("model"):
        why_fb = model_health.error_label(fb.get("error", ""))
        how_fb = "实测不可用" if fb.get("probed") else "冷却中"
        text += f"。原定模型 {fb.get('harness') or plan['harness']}:{fb['model']} {why_fb}（{how_fb}），已自动改用 {plan['harness']}:{plan['model']}"
    text = joined(text, link_back(env, request, app.harness.context, record["topic_id"], text=prompt, after=0))
    return done(path, record, reply(True, text, topic_id=record["topic_id"], label=label, root_message_id=root,
                                     started=bool(plan["start"])))


def _place(env, request, path, record, chat, token):
    """Where the topic goes (``place``), decided once, and the root it takes from that: the owner's question for a
    话题区."""
    if placement.feishu_quiet() and record.get("plan", {}).get("start", True):
        if "area_root" not in record:
            record["area_root"], record["area_taken"] = "", False
            save(path, record)
        return
    if "area_root" not in record:  # Decided once: a second try opens the topic the same way.
        record["area_root"], record["area_taken"] = place(env, request, chat)
        save(path, record)
    if record.get("area_root") and not record.get("root_message_id"):
        # A 话题区: its thread hangs under the owner's question (core/topics.py claim_area_root).
        claim_area_root(env.state_dir, chat, record["area_root"])
        record["root_message_id"] = record["area_root"]
        save(path, record)


def send_root(env, path, record, chat, title, config, token) -> bool:
    """The topic card at the top level as the topic's root, when ``_place`` gave it none; whether it has a root."""
    if record.get("root_message_id"):
        return True
    if placement.feishu_quiet() and record.get("plan", {}).get("start", True):
        # Quiet direct launch: assign a deterministic local root without sending a Feishu topic card.
        record["root_message_id"] = f"quiet-topic-{token}"
        save(path, record)
        return True
    def created(card_id):
        record["card_id"] = card_id  # Kept first: a second try sends the same card.
        save(path, record)
    card_id, root = env.messenger.create_and_send_card(
        env.profile, chat, topic_card(title, why=record["why"], config=config), env.voice.key("main-topic", token),
        voice=env.voice, card_id=record.get("card_id", ""), on_created=created)
    if not root:
        return False
    record.update(card_id=card_id, root_message_id=root)
    save(path, record)
    return True


def bind_topic(env, app, request, path, record, args, event, config, kind="main", *, defer_number=False) -> str:
    """The topic's topic.json: its Harness, where it came from (``kind``: "main" the butler's, "web" the page's,
    app/web_launch.py), and the model settings when it starts at once; then its topic card numbered (unless
    ``defer_number`` is True, in which case the caller numbers the card asynchronously after finalizing ``record``).
    Its label ('' when it has no number yet)."""
    plan, title = record["plan"], record["title"]
    target = topic_context(app.harness.context, event, app.store.sessions_dir)
    origin = {"kind": kind, "request": request.id, "job_key": request.job_key, "why": record["why"],
              "user_requested": args.get("user_requested") is True,
              "title": title, "at": record["at"]}
    lead = lead_of(env, request)
    sched_pid = arg_text(args.get("_project_id")) if _is_scheduled(request, args) and projects.enabled() else ""
    if not record.get("topic_id"):
        with topic_lock(target), LOCK:
            data = read_topic(target)
            data.update(harness_id=plan["harness"], binding_revision=1, origin=origin)
            items = criteria.clean(args.get("criteria"))
            if items:  # 完成标准 (core/criteria.py): each turn is told them, its answer card shows those not met.
                data[criteria.KEY] = items
            if lead is not None:  # Written with the binding: the thread's first turn is queued only after it.
                data["project"] = projects.project_field(lead[0], projects.MEMBER)
            elif sched_pid:
                data["project"] = projects.project_field(sched_pid, projects.MEMBER)
            from covey.core import lanes as core_lanes
            explicit_lane = core_lanes.normalize(args.get("lane"))
            if explicit_lane:
                data["lane"] = explicit_lane
            elif lead is not None or sched_pid:
                parent_pid = lead[0] if lead is not None else sched_pid
                parent_rec = projects.read_record(Path(env.state_dir), parent_pid)
                inherited_lane = projects.lane_of(parent_rec) or (core_lanes.SIDE if core_lanes.enabled() else "")
                if inherited_lane:
                    data["lane"] = inherited_lane
            if plan["start"]:
                data.update(model=plan["model"], effort=plan["effort"], model_settings_snapshot=True,
                            workspace_name=plan["workspace"], workdir=plan["workdir"],
                            workspace_locked=True, harness_locked=True)
                if plan["work_mode"]:
                    data["work_mode"] = plan["work_mode"]
                if plan["redaction"]:
                    data[REDACTION_KEY] = True
                if isinstance(plan.get("worktree"), dict):
                    data["worktree"] = dict(plan["worktree"])
            else:
                data["origin"]["launch"] = launch_draft(plan)
            write_json(target.history_path.parent / "topic.json", data, ensure_ascii=False, indent=2)
        record["topic_id"] = target.topic_id
        record.pop("worktree_planned", None)
        save(path, record)
        if plan["start"]:
            touch_workspace(target.state_dir, target.default_workdir, plan["workspace"])
    label = topic_label(Path(env.state_dir), record["topic_id"])
    if not defer_number and label and not record.get("numbered") and record.get("card_id"):
        record["numbered"] = number_card(env, path, record, topic_card(title, label=label, why=record["why"],
                                                                         config=config))
    return label


def _enqueue(env, app, request, record, chat, prompt, event, token, label) -> bool:
    """The topic's first turn queued once (its message id "main-" + the request's token): the owner's words on its
    card, the butler's ``prompt`` handed on to its model (app/butler_handoff.py); whether the queue refused it
    (the model settings could not be told)."""
    mid = "main-" + token
    if find_job_record(Path(env.state_dir), mid) or app.runtime.jobs.settling(mid):
        return False
    ctx = app.submission.event_context(app.harness.context, event)
    owner, items = handed(env, request, ctx)
    content = butler_handoff.shown(owner, prompt, items)
    read_only = record["plan"].get("read_only") is True
    task_prompt = prompt
    if record["plan"].get("dirty_source") and isinstance(record["plan"].get("worktree"), dict):
        wt = record["plan"]["worktree"]
        short_base = str(wt.get("base_commit") or "")[:8]
        ref_label = wt.get("base_ref") or short_base or "主干"
        task_prompt = (f"注：源目录存在未提交改动；本话题运行在自动创建的独立 worktree（分支 {wt.get('branch')}，"
                       f"基于 {ref_label} {short_base}），未带入源目录未提交改动。\n\n{prompt}")
    sent = butler_handoff.handoff_prompt(butler_handoff.START, label=label, title=record["title"], task=task_prompt, owner=owner,
                                       items=items, read_only=read_only)
    append_history(ctx.history_path, "user", content, {"message_id": mid})
    return app.submission.enqueue_chat_job(ctx, content, chat, mid, prompt_content=sent, title=record["title"],
                                           read_only=read_only) is None


def place(env, request, chat) -> tuple:
    """(area root, taken) of a topic ``request`` opens, decided once: a 话题区 (docs/butler.md 话题), its thread
    hanging under the owner's question the request answers, the area root; a message has one thread, so a second
    topic opened on the same question gets a topic card at the top level as its root (area root '', taken), and so does
    one whose question's thread holds the 派发卡 of a topic_send before it (core/dispatch_records.py threaded). ('',
    False) with the switch off or that message not known: the topic card and its thread, as before."""
    if not butler.enabled():
        return "", False
    number = butler_handoff.message_number(request.args.get("message"))
    if number is not None and lead_of(env, request) is None:
        owner = butler_handoff.asked(env.state_dir, request.job_key).only(number).message_id
    else:
        owner = butler_job_owner_message(env.state_dir, request.job_key)
    if not owner or not owner.startswith("om_"):
        return "", False
    held = message_topic(Path(env.state_dir), chat, owner)
    free = (not held or is_butler_topic(held, chat)) and not dispatch_records.threaded(env.state_dir, chat, owner)
    return owner if free else "", not free


def number_card(env, path, record, card):
    """Replace the topic card whole with its number (one write, its sequence reserved before it goes, never
    reused); whether CardKit confirmed. Unconfirmed, the card keeps its title alone."""
    handle = file_card(path, record, shared=False)
    with handle.lock:
        sequence = reserve(handle)
        result = env.messenger.put_card(env.profile, record["card_id"], card, sequence=sequence,
                                        key=f"main-topic-{path.stem[:24]}-{sequence}", timeout=3)
    if result is None:
        env.runtime.log(f"topic card not numbered topic={record['topic_id'][:12]}")
    return result is not None


# topic_send ----------------------------------------------------------------------------------------------------

def live_turn(app, ctx, chat):
    """The topic's task here a supplement goes to (app/runtime.py supplement_target): the one that runs, else the one
    queued; None when it has none."""
    return app.runtime.jobs.supplement_target(ctx.topic_id, chat)


def steered_words(job, saved) -> str:
    """Where a supplement went, as the sender is told: the task that took it, by its number, and how."""
    if saved.get("merged"):
        return f"并进排队中的任务 #{job.job_id}，它开始时一起处理"
    if saved.get("status") == "held":
        return f"送进刚开始的任务 #{job.job_id}，它准备好后自动送入"
    return f"作为补充送入正在跑的任务 #{job.job_id}，已送达"


def hand_line(env, ctx, chat, request, record, kind, owner, text, items, token):
    """The line the topic's thread gets when topic_send hands it the owner's words (app/butler_handoff.py thread_line):
    a card whose whole block opens the owner's message at its place in the chat (thread_card), as text when that place cannot be read. The card's message id is
    the request record's ``thread_message_id``: the hook under the owner's message opens the thread at it
    (app/butler_reply.py hook_topics). Its key is the one the text always had, the card's that key's "-card"."""
    if placement.feishu_quiet():
        return
    from covey.app.answer_cards import ask_url

    try:
        butler_record = find_job_record(Path(env.state_dir), request.job_key) or {}
        back = (ask_url(env.state_dir, butler_record, profile=env.profile, log=env.runtime.log)
                if butler_record and not (owner.lead and not owner.said) else "")
    except Exception as exc:  # noqa: BLE001 - the line as text
        env.runtime.log(f"handoff line link unavailable: {type(exc).__name__}")
        back = ""

    def keep(message_id):
        record["thread_message_id"] = message_id
    env.messenger.reply(ctx, chat, butler_handoff.thread_line(kind, owner, text, items), env.voice.key("main-send", token),
                        voice=env.voice, card=butler_handoff.thread_card(kind, owner, text, items, back), on_card=keep)


def set_criteria(env, ctx, raw):
    """The topic's completion criteria replaced by the call's ``criteria`` (core/criteria.py clean; an empty list takes
    them away), under LOCK, no Feishu call; the new ones, None when the call gave none."""
    items = criteria.clean(raw)
    if items is None:
        return None
    with LOCK:
        data = read_topic(ctx)
        if items:
            data[criteria.KEY] = items
        else:
            data.pop(criteria.KEY, None)
        write_json(ctx.history_path.parent / "topic.json", data, ensure_ascii=False, indent=2)
    return items


def _topic_lock_ctx(state: Path, topic_id: str):
    """Canonical ``topic_lock`` context matching ``project_members.topic_ctx`` regardless of mock ``ctx.history_path``."""
    return SimpleNamespace(history_path=topic_file(state, topic_id).parent / "history.jsonl")


def _lead_member_still_valid(state: Path, expected_pid: str, topic_id: str) -> bool:
    """Verify under ``projects.lock_records`` (local disk read only, zero network calls) that ``topic_id`` is still an
    active member of ``expected_pid``."""
    if not expected_pid or not topic_id:
        return True
    with projects.lock_records(state, expected_pid):
        found = projects.topic_project(state, topic_id)
        if found is None or found.role != projects.MEMBER or found.id != expected_pid:
            return False
        rec = projects.read_record(state, expected_pid)
        return bool(rec) and topic_id in (rec.get("threads") or ())


def topic_send(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, NO_CHAT)
    text, note = arg_text(request.args.get("text")), arg_text(request.args.get("note"), 100)
    if not text:
        return reply(False, "text 不能为空：写这次交给它的事。")
    if butler_handoff.choice_error(request.args.get("attachments")):
        return reply(False, butler_handoff.choice_error(request.args.get("attachments")))
    if lead_of(env, request) is None:
        msg_err = butler_handoff.message_error(request.args.get("message"), butler_handoff.asked(env.state_dir, request.job_key))
        if msg_err:
            return reply(False, msg_err)
    found = find_topic(env, chat, request.args.get("topic"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, topic = found
    label = topic_label(Path(env.state_dir), ctx.topic_id) or arg_text(request.args.get("topic"))
    if projects.enabled() and lead_of(env, request) is None and projects.is_member_topic(Path(env.state_dir), ctx.topic_id):
        # A project's thread takes words through the project's lead (project_send), which knows what the others are doing.
        return reply(False, f"{label or '这个话题'} 是专项的话题，不能直接转话：用 projects_list 查专项的 id，"
                            "再用 project_send 把话交给负责人，由它决定要不要再开话题。")
    path, token = record_path(env.state_dir, request), request_token(request)
    mid, words = "main-" + token, composed(text, note)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]
    from covey.core import run_dir
    data = {"topic_id": ctx.topic_id, "label": label}
    try:
        send_intent = run_dir.begin_inflight_intent(
            Path(env.state_dir), kind="topic_send", key=str(request.id),
            detail=f"topic_send {label}", shutdown=getattr(getattr(env, "runtime", None), "shutdown", None),
        )
    except run_dir.UncertainIntentError as exc:
        return done(path, record, reply(False, f"转给 {label} 的上一条请求结果不确定（{exc}），不会重复发送。", **data, uncertain=True))
    if send_intent is None:
        return reply(False, "服务正在自动重启恢复，请几秒后再转。")
    try:
        with run_dir.track_intent(send_intent):
            record = {"request": request.id, "job_key": request.job_key, "chat_id": chat, "topic_id": ctx.topic_id,
                      "at": time.time(), **({"note": note} if note else {})}  # The note: the card's 转给 line.
            save(path, record)
            changed = set_criteria(env, ctx, request.args.get("criteria"))
            if changed is not None:
                data["criteria"] = changed
            title = arg_text(request.args.get("title"), 40) or topic_title(Path(env.state_dir), ctx.topic_id)
            owner, items = handed(env, request, ctx)
            job = live_turn(app, ctx, chat)

            def end(answer):
                if answer.get("ok"):  # Handed on: it may be the topic whose result goes back to the asking one (交回).
                    answer = {**answer, "text": joined(answer["text"], link_back(env, request, ctx, ctx.topic_id, text=text))}
                return done(path, record, answer)

            expected_pid = str(request.args.get("_expected_project_id") or "").strip()
            lock_ctx = _topic_lock_ctx(Path(env.state_dir), ctx.topic_id) if expected_pid else None
            if expected_pid and not _lead_member_still_valid(Path(env.state_dir), expected_pid, ctx.topic_id):
                send_intent.commit()
                return end(reply(False, f"{label} 已不在当前专项内，未派活。", **data, membership_changed=True))

            if job is not None:
                shown = butler_handoff.shown(owner, text, items)
                steer = butler_handoff.handoff_prompt(butler_handoff.STEER, label=label, title=title, task=text, owner=owner,
                                                    items=items, extra=note)
                next_prompt = butler_handoff.handoff_prompt(butler_handoff.NEXT, label=label, title=title, task=text, owner=owner,
                                                            items=items, extra=note)
                if expected_pid:
                    # Serialize final membership re-check + local steer against project_members.move_topic via
                    # topic_lock; projects.lock_records is released BEFORE deliver_steer (zero network under record lock).
                    with topic_lock(lock_ctx):
                        if not _lead_member_still_valid(Path(env.state_dir), expected_pid, ctx.topic_id):
                            send_intent.commit()
                            return end(reply(False, f"{label} 已不在当前专项内，未派活。", **data, membership_changed=True))
                        remember_topic_message(Path(env.state_dir), ctx.topic_id, chat, mid)
                        try:
                            saved = app.steering.deliver_steer(ctx, job, steer, mid, shown=shown,
                                                               requeue={"text": shown, "prompt": next_prompt})
                        except SteerUncertain as exc:
                            send_intent.mark_uncertain(reason=type(exc).__name__)
                            return end(reply(False, f"补充可能已送到 {label} 的任务 #{job.job_id}，送达没有确认（{exc}）；"
                                                    "不会重发，别再转一次。", **data, job_id=job.job_id, uncertain=True))
                        except SteerRefused as exc:  # Nothing was sent (rule 6).
                            send_intent.commit()
                            return end(reply(False, f"没有送进 {label} 正在跑的任务 #{job.job_id}：{exc}。没有发出；"
                                                    "等这一轮结束后再转，或者告诉主人。", **data, job_id=job.job_id))
                else:
                    remember_topic_message(Path(env.state_dir), ctx.topic_id, chat, mid)
                    try:
                        saved = app.steering.deliver_steer(ctx, job, steer, mid, shown=shown,
                                                           requeue={"text": shown, "prompt": next_prompt})
                    except SteerUncertain as exc:
                        send_intent.mark_uncertain(reason=type(exc).__name__)
                        return end(reply(False, f"补充可能已送到 {label} 的任务 #{job.job_id}，送达没有确认（{exc}）；"
                                                "不会重发，别再转一次。", **data, job_id=job.job_id, uncertain=True))
                    except SteerRefused as exc:  # Nothing was sent (rule 6).
                        send_intent.commit()
                        return end(reply(False, f"没有送进 {label} 正在跑的任务 #{job.job_id}：{exc}。没有发出；"
                                                "等这一轮结束后再转，或者告诉主人。", **data, job_id=job.job_id))
                send_intent.mark_io_started()
                hand_line(env, ctx, chat, request, record, butler_handoff.STEER, owner, text, items, token)
                dispatch_card(env, request, ctx.topic_id, mid=job.message_id, **project_hint(request))
                ans = end(reply(True, f"已转给 {label}：{steered_words(job, saved)}。",
                                **data, job_id=job.job_id, steered=True))
                send_intent.commit()
                return ans
            if not workspace_locked(ctx):
                send_intent.commit()
                return end(reply(False, f"{label} 还在等主人点启动卡上的开始，没有转；等它开工后再转。", **data))
            if expected_pid:
                # Serialize final membership re-check + local enqueue against project_members.move_topic via
                # topic_lock (exact same lock scope as submit_topic_job); projects.lock_records is released BEFORE
                # enqueue_chat_job, and hand_line / dispatch_card run outside all locks (AGENTS rules 1 & 2).
                with topic_lock(lock_ctx):
                    if not _lead_member_still_valid(Path(env.state_dir), expected_pid, ctx.topic_id):
                        send_intent.commit()
                        return end(reply(False, f"{label} 已不在当前专项内，未派活。", **data, membership_changed=True))
                    waiting = len(app.questions.pending_questions(ctx, chat))
                    if app.workspace_command(ctx, words, chat, mid, "\n".join(attachment_block(items))):
                        send_intent.commit()
                        if waiting:
                            return end(reply(True, f"已转给 {label}：它在等主人回答问题，这条没有开下一轮，按话题里的消息处理"
                                                   "（只有一道题时作为回答，否则留给下一次回答），结果看话题。", **data, steered=False))
                        return end(reply(False, f"{label} 没有开下一轮：它的结果或问题卡还没送达，话题里有说明。", **data))
                    if not (find_job_record(Path(env.state_dir), mid) or app.runtime.jobs.settling(mid)):
                        send_intent.mark_io_started()
                        content = butler_handoff.shown(owner, text, items)
                        append_history(ctx.history_path, "user", content, {"message_id": mid})
                        sent = butler_handoff.handoff_prompt(butler_handoff.NEXT, label=label, title=title, task=text, owner=owner,
                                                           items=items, extra=note)
                        if app.submission.enqueue_chat_job(ctx, content, chat, mid, prompt_content=sent, title=title) is None:
                            send_intent.commit()
                            return end(reply(False, f"{label} 的下一轮没有提交：模型配置无法确认。", **data))
                hand_line(env, ctx, chat, request, record, butler_handoff.NEXT, owner, text, items, token)
                dispatch_card(env, request, ctx.topic_id, **project_hint(request))
                answer = end(reply(True, f"已转给 {label}：它已经停了，开了下一轮。", **data, steered=False))
                send_intent.commit()
                return answer
            send_intent.mark_io_started()
            hand_line(env, ctx, chat, request, record, butler_handoff.NEXT, owner, text, items, token)
            # As a message written in the topic: its open question takes it, and a topic whose result or question card
            # has not arrived takes nothing.
            waiting = len(app.questions.pending_questions(ctx, chat))
            if app.workspace_command(ctx, words, chat, mid, "\n".join(attachment_block(items))):
                send_intent.commit()
                if waiting:
                    return end(reply(True, f"已转给 {label}：它在等主人回答问题，这条没有开下一轮，按话题里的消息处理"
                                           "（只有一道题时作为回答，否则留给下一次回答），结果看话题。", **data, steered=False))
                return end(reply(False, f"{label} 没有开下一轮：它的结果或问题卡还没送达，话题里有说明。", **data))
            if not (find_job_record(Path(env.state_dir), mid) or app.runtime.jobs.settling(mid)):
                content = butler_handoff.shown(owner, text, items)
                append_history(ctx.history_path, "user", content, {"message_id": mid})
                sent = butler_handoff.handoff_prompt(butler_handoff.NEXT, label=label, title=title, task=text, owner=owner,
                                                   items=items, extra=note)
                # Its card is headed by the topic's title, not the owner's words about where it goes.
                if app.submission.enqueue_chat_job(ctx, content, chat, mid, prompt_content=sent, title=title) is None:
                    send_intent.commit()
                    return end(reply(False, f"{label} 的下一轮没有提交：模型配置无法确认。", **data))
            dispatch_card(env, request, ctx.topic_id, **project_hint(request))
            answer = end(reply(True, f"已转给 {label}：它已经停了，开了下一轮。", **data, steered=False))
            send_intent.commit()
            return answer
    except BaseException as exc:
        if not send_intent.settled:
            if send_intent.io_started:
                send_intent.mark_uncertain(reason=type(exc).__name__)
            else:
                send_intent.abort()
        raise


# topic_fork ----------------------------------------------------------------------------------------------------

def topic_fork(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, NO_CHAT)
    title, prompt = arg_text(request.args.get("title"), 40), arg_text(request.args.get("prompt"))
    if not title or not prompt:
        return reply(False, "title 和 prompt 都不能为空。")
    if butler_handoff.choice_error(request.args.get("attachments")):
        return reply(False, butler_handoff.choice_error(request.args.get("attachments")))
    if lead_of(env, request) is None:
        msg_err = butler_handoff.message_error(request.args.get("message"), butler_handoff.asked(env.state_dir, request.job_key))
        if msg_err:
            return reply(False, msg_err)
    found = find_topic(env, chat, request.args.get("topic"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, _ = found
    label = topic_label(Path(env.state_dir), ctx.topic_id) or arg_text(request.args.get("topic"))
    path, token = record_path(env.state_dir, request), request_token(request)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]
    records = app.harness.topic_records(ctx, chat)
    if not record.get("fork_topic_id") and (live_turn(app, ctx, chat) is not None
                                            or any(r.get("status") in RUNNING for r in records)):
        return reply(False, f"{label} 正在跑，现在不能分叉；要把话交给它，用 topic_send 作为补充。")
    source = next((r for r in records if r.get("status") in FINISHED), None)
    if source is None:
        return reply(False, f"{label} 还没有结束的任务，不能分叉。")
    from covey.core import run_dir
    try:
        fork_intent = run_dir.begin_inflight_intent(
            Path(env.state_dir), kind="topic_fork", key=str(request.id),
            detail=f"topic_fork {label}", shutdown=getattr(getattr(env, "runtime", None), "shutdown", None),
        )
    except run_dir.UncertainIntentError as exc:
        return reply(False, f"分叉 {label} 的上一条请求结果不确定（{exc}），不会重复分叉。", uncertain=True)
    if fork_intent is None:
        return reply(False, "服务正在自动重启恢复，请几秒后再试。")
    try:
        with run_dir.track_intent(fork_intent):
            record.update(request=request.id, job_key=request.job_key, chat_id=chat, source=ctx.topic_id,
                          job_id=source["job_id"], at=record.get("at") or time.time())
            save(path, record)
            click = "main-" + token
            if "area_root" not in record:  # Decided once, as topic_start's (_open).
                record["area_root"], record["area_taken"] = place(env, request, chat)
                save(path, record)
            fork_intent.mark_io_started()
            set_failure(None)
            forks = app.forks.create_fork(ctx, chat, source, click, area=record.get("area_root") or "")
            fork = next(f for f in forks if f.get("token") == fork_token(ctx.topic_id, click))
            record.update(fork_topic_id=fork["topic_id"], root_message_id=fork["root_id"])
            save(path, record)
            new_topic = load_topic(Path(env.state_dir), fork["topic_id"])
            if not (new_topic.get("origin") or {}).get("request"):
                with LOCK:
                    new_topic = load_topic(Path(env.state_dir), fork["topic_id"])
                    new_topic["origin"] = {"kind": "main", "request": request.id, "job_key": request.job_key, "why": "",
                                           "user_requested": False, "title": title,
                                           "at": record["at"], "fork_of": ctx.topic_id}
                    write_json(Path(env.state_dir) / "topics" / fork["topic_id"] / "topic.json", new_topic,
                               ensure_ascii=False, indent=2)
            new_label = topic_label(Path(env.state_dir), fork["topic_id"])
            target_app = env.topics.apps[new_topic["harness_id"]]
            mid = "main-" + token
            if not (find_job_record(Path(env.state_dir), mid) or target_app.runtime.jobs.settling(mid)):
                target = target_app.submission.event_context(
                    target_app.harness.context, {"chat_id": chat, "message_id": fork["root_id"]})
                owner, items = handed(env, request, target)
                content = butler_handoff.shown(owner, prompt, items)
                sent = butler_handoff.handoff_prompt(butler_handoff.FORK, label=new_label, title=title, task=prompt, owner=owner,
                                                   items=items, source=label)
                append_history(target.history_path, "user", content, {"message_id": mid})
                target_app.submission.enqueue_chat_job(target, content, chat, mid, prompt_content=sent, title=title)
            data = {"topic_id": fork["topic_id"], "label": new_label, "root_message_id": fork["root_id"],
                    "source_topic_id": ctx.topic_id, "source_job_id": source["job_id"]}
            answer = done(path, record, reply(True, f"已从 {label} 的任务 #{source['job_id']} 分叉出 {new_label}「{title}」，"
                                              "第一轮已提交。", **data))
            fork_intent.commit()
            return answer
    except BaseException as exc:
        if not fork_intent.settled:
            if fork_intent.io_started:
                failure = last_failure()
                if (isinstance(exc, ValueError) and (failure is None or not is_ambiguous_failure(failure))
                        and not record.get("fork_topic_id")):
                    fork_intent.abort()
                else:
                    fork_intent.mark_uncertain(reason=getattr(failure, "category", "") or type(exc).__name__)
            else:
                fork_intent.abort()
        raise


TOOLS = {"topic_start": topic_start, "topic_send": topic_send, "topic_fork": topic_fork}
