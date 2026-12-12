"""The cards a finished turn's answer went out on (cards/answer_card.py): what they say under the answer and keeping
their 产物 up to date.

- ``inputs`` and ``outputs``: the 输入 and 输出 lines of a job (app/turns/answer_delivery.py ``AnswerParts``, app/butler/butler_relay.py).
- The 产物 panel itself is app/artifacts.py answer_files (cards/artifact_panels.py drive_artifact_panel by ARTIFACTS_ID, folded unless
  something failed).
- The record <state>/answer-cards/<job key>.json lists each card the turn's answer went out on that shows 产物: the
  answer card in the topic (or the small card after an answer sent as Markdown or a file) and its relay at the top
  level: {schema_version, job_key, cards: [{where, message_id, card, status}]}, ``card`` as sent, ``status`` the
  ledger's when its panel was drawn. A 话题区 question's top-level copy showing the asking turn's 产物 is listed
  too (``register_copy``: where COPY, its question's ``token``, no ``card``): it is a CardKit card whose form
  changes, so it is repainted whole from its question record (app/questions/question_display.py paint_mirror), never patched
  here. Removed by the daily maintenance after TEMPORARY_DAYS untouched
  (core/maintenance_rules.py Temporary). The task card then leaves 产物 out.
  Its ``outgoing`` is what a saved reply goes out as (app/turns/saved_send.py keep: its key, place and cards before they
  are sent), so a redelivery under that key sends the same card; written for every saved reply sent on its own.
- ``refresh``: once the upload ends (app/artifacts.py), or the owner's 重新上传 on one of them, each card whose panel
  says otherwise is replaced whole (Messenger.patch_card; outside the record's lock, rule 1; last write wins, so
  no sequence). A failed write is a log line: the card keeps 上传中 and its 重新上传."""
from __future__ import annotations

import copy
import os
import time
from pathlib import Path

from covey.cards.relay_card import HINT_ID
from covey.cards.answer_card import (ARTIFACTS_ID, MEMORY_ID, NOT_FOUND, STAGE, acceptance_element, criteria_element,
                                     input_parts, output_parts, repo_check_element)
from covey.cards.elements import replace_element
from covey.cards.review import answer_card, answer_lead, answer_summary, bare_answer_summary
from covey.core import collab, criteria, delivery_pipeline, repo_check, turn_source
from covey.core.checkpoint import (checkpoint_acceptance, checkpoint_delivery, delivery_commits, read_checkpoint,
                                   shows_change)
from covey.core.diff import missing_in_repos
from covey.core.locks import resource_lock
from covey.core.metrics import job_took
from covey.core.state import keyed_json_path, read_json, read_object, write_json
from covey.core.text import feishu_reply_id
from covey.core.message_ref import is_feishu_message_id
from covey.core.topics import topic_label
from covey.feishu.message_request import optimize_markdown
from covey.feishu.messenger import CardWriteOp, deliver_card
from covey.feishu.transport import CardErrorCode

FOLDER = "answer-cards"
# An answer card listed for its figure's buttons alone (app/turns/saved_send.py send_saved): it shows no 产物.
FIGURE = "figure"
SCHEMA = 1
COPY = "question"  # ``where`` of a 话题区 question's top-level copy (app/questions/question_display.py mirror).
PATCH_WAITS = (2, 5)  # Seconds before a 产物 write Feishu refused as too frequent is tried again (``patched``).
TOO_FREQUENT = frozenset({CardErrorCode.PATCH_TOO_FREQUENT, CardErrorCode.CARD_TOO_FREQUENT})


def record_path(state_dir, key) -> Path:
    return keyed_json_path(state_dir, FOLDER, key)


def inputs(job, harness, snapshot=None, ctx=None) -> list:
    """输入 of ``job`` run by the Harness ``harness`` (its spec: name, title), always its five parts: the
    Harness, the provider as the 换配置 card names it, the model's name, the reasoning budget and the workspace. No model chosen, or Claude Code's "Default (recommended)" (core/menu_choice.py NATIVE: the
    Harness picks): the one the turn ran as its process ``snapshot`` names it (Claude's, app/launch_models.py
    shown_model: Opus 5.5, T718), else the entry's name, else 默认模型; no budget chosen, the one its context ``ctx``
    (core/jobs.py context_for_job) ran with, else 默认."""
    from covey.app.launch_models import shown_model
    from covey.core.menu_choice import NATIVE
    from covey.core.providers import menu_name, provider_of

    spec = getattr(harness, "spec", None)
    title = str(getattr(spec, "title", "") or "")
    model = str(getattr(job, "model", "") or "")
    label = str(getattr(job, "model_label", "") or "")
    ran = (snapshot or {}).get("model") if isinstance(snapshot, dict) else None
    state_dir = getattr(ctx, "state_dir", None)
    if ran and model in ("", NATIVE):
        name = shown_model(state_dir, getattr(spec, "name", ""), ran) if state_dir else str(ran)
    else:
        name = label.rsplit(" · ", 1)[-1] if label else model.rsplit("/", 1)[-1] if model else ""
    name = name or "默认模型"
    provider = provider_of(str(getattr(spec, "name", "") or ""), model)
    source = menu_name(provider, title) if provider is not None else ""
    effort = str(getattr(job, "effort", "") or "") or str(getattr(ctx, "effort", "") or "") or named_effort(model)
    # The card's workspace (app/clicks/cards.py card_facts), else the one its context ran in.
    workspace = str(getattr(job, "workspace_label", "") or "") or str(getattr(ctx, "workspace_name", "") or "")
    return input_parts(title, source, name, effort, workspace)


def named_effort(model) -> str:
    """The budget a preset runs by its name alone (a budget preset run as it is, effort '', app/launch_models.py
    catalog_view: gemini-4-argon_reasoning_high is high), '' for any other model."""
    from covey.core.model_names import PRESET_RE

    named = PRESET_RE.fullmatch(str(model or "").rsplit("/", 1)[-1])
    return str(named["effort"] or "") if named else ""


def took(job, snapshot=None):
    """The run's 用时 (core/metrics.py job_took with no gate: the task card's, the status card's)."""
    return job_took(getattr(job, "timings", None), snapshot)


def outputs(job, snapshot) -> list:
    return output_parts(snapshot, took(job, snapshot))


def _field(job, name) -> str:
    return str(getattr(job, name, "") or (job.get(name) if isinstance(job, dict) else "") or "")


def files_changed(job) -> bool:
    """Whether the Bridge saw ``job``'s turn change files in its workspace: core/diff.py finalize_job_diff writes the
    turn's diff (``diff_json_path``) only when it found a file changed."""
    path = _field(job, "diff_json_path")
    return bool(path) and Path(path).is_file()


def change(job, state_dir=None) -> dict:
    """The 改动 of ``job`` for its answer card's fold (cards/answer_card.py change_element): its checkpoint's
    ``delivery`` (core/checkpoint.py checkpoint_delivery, as written) when the turn changed code (``shows_change``:
    a commit, or files changed and a delivery), else {}. With NOT_FOUND too when no repository the turn wrote to has a
    commit for an id it names (``absent_commits``), so the card marks what the model wrote wrong, and STAGE when this
    machine can tell where its commits are now (core/delivery_pipeline.py card_stage: 排队等合入, 本机与网页已生效…)."""
    path = _field(job, "checkpoint_path")
    found = checkpoint_delivery(read_checkpoint(Path(path))) if path else {}
    if not (found and shows_change(found, files_changed(job))):
        return {}
    absent = absent_commits(job, found, state_dir)
    if absent:
        found = {**found, NOT_FOUND: absent}
    # Where the commits are now, measured as the card goes out (core/delivery_pipeline.py: local files and git, no request):
    # what the model wrote under 部署 is its own claim, this is what the machine says.
    stage = delivery_pipeline.card_stage(state_dir, delivery_commits(found)) if state_dir and not _field(job, "device") else ""
    return {**found, STAGE: stage} if stage else found


COMMIT_DIRS = 6  # Repositories of written_dirs: one bounded git call each, before the answer goes out.


def written_dirs(job, state_dir) -> list:
    """One directory for each repository ``job``'s commits may be in: its workdir's and, given ``state_dir``, those its
    topic uses (core/topic_repos.py: the written ones first, each its worktree, else its checkout). A worktree and its
    checkout share one repository (``topic_repos.repo_of``), so a commit made in either, or in a worktree the turn made
    by hand, is found in whichever is asked: each repository is asked once. A directory no repository is in (the workdir
    of a topic that started in the home) is left out. [] when more than COMMIT_DIRS repositories are: then it cannot be
    told, rather than call a commit of one left out missing. A commit any of them has is not missing."""
    found = [_field(job, "workdir")]
    topic = _field(job, "topic_id")
    from covey.core import topic_repos
    if state_dir and topic:
        from covey.core.state import read_json
        from covey.core.topics import topic_file
        try:
            entries = topic_repos.of_topic(read_json(topic_file(Path(state_dir), topic)))
        except (OSError, ValueError):
            entries = []
        for entry in sorted(entries, key=lambda entry: entry.mode != "write"):
            found += [topic_repos.where(entry), entry.path]
    repos = {}
    for where in dict.fromkeys(str(where) for where in found if where):
        # A directory that is gone is not asked: its parents' repository would answer for it.
        repo = topic_repos.repo_of(where) if os.path.isdir(where) else ""
        if repo:
            repos.setdefault(repo, where)
    return list(repos.values()) if len(repos) <= COMMIT_DIRS else []


def absent_commits(job, delivery, state_dir=None) -> list:
    """The commit ids ``delivery`` names that no repository of ``written_dirs`` has (core/diff.py missing_in_repos: a
    bounded git call each, never under a lock: a turn's delivery and its relay take none); [] when there are none or it
    cannot be told: a turn on a device (its workdir is there), no workdir, not a repository, no git, too slow."""
    if _field(job, "device") or not _field(job, "workdir"):
        return []
    commits = tuple(delivery_commits(delivery))
    where = tuple(written_dirs(job, state_dir))
    key, now = (where, commits), time.monotonic()
    found = _ABSENT.get(key)
    if found is None or now - found[0] > ABSENT_SECONDS:
        found = (now, missing_in_repos(where, commits) or [])
        _ABSENT.pop(key, None)
        _ABSENT[key] = found
        while len(_ABSENT) > ABSENT_KEPT:
            _ABSENT.pop(next(iter(_ABSENT)))
    return list(found[1])


# The answer card and its relay ask about the same commits of one turn one after the other: the second is not asked again.
ABSENT_SECONDS, ABSENT_KEPT = 120, 32
_ABSENT: dict = {}


def notes(state_dir, job) -> list:
    """The parts between an answer's 改动 and its 输入/输出 box (cards/answer_card.py tail's ``notes``): what to check of
    a UI change or a turn the owner asked to accept (the checkpoint's acceptance, ``acceptance_element``, #21), then the
    completion criteria of ``job``'s topic its turn's checkpoint does not mark met (core/criteria.py unmet,
    ``criteria_element``, #22), then with 仓库出口检查 on (core/repo_check.py) the line of what its turn wrote into a
    repository that it should not have (``repo_check_element``, from the turn's diff.json). [] without any."""
    path = _field(job, "checkpoint_path")
    cp = read_checkpoint(Path(path)) if path else {}
    items = criteria.read(state_dir, _field(job, "topic_id"))
    found = (acceptance_element(checkpoint_acceptance(cp)), criteria_element(criteria.unmet(items, cp)) if items else None,
             repo_check_element(repo_check.kept(_field(job, "diff_json_path"))) if repo_check.enabled() else None)
    return [element for element in found if element]


ANSWER_HEADING = "用户补充回答"  # How an answer form's turn begins (app/answers.py): 你答, not 你问.


def ask_link(state_dir, chat, topic_id, message_id, profile=None, fetch=None, chat_place=False) -> str:
    """The applink that opens the owner's message ``message_id``: its thread at it (its root when it is one), else
    its place in the chat (app/topic_links.py, the message read once and kept under ``topic_id``); '' when it
    cannot be read. ``chat_place``: its place in the chat first (the butler's own turns, ``ask_url``)."""
    from covey.app.topic_links import message_link, place_of, thread_link

    if not is_feishu_message_id(message_id):
        return ""
    if fetch is None:
        from covey.feishu.message_read import fetch_message_detail as fetch
    where = place_of(state_dir, topic_id, message_id, profile, fetch)
    if chat_place and where.get("position"):
        return message_link(chat, where["position"])
    if where.get("thread_id"):
        return thread_link(chat, where["thread_id"], where.get("thread_position") or "-1")
    return message_link(chat, where["position"]) if where.get("position") else ""


def _get(record, name):
    return record.get(name) if isinstance(record, dict) else getattr(record, name, None)


def turn_messages(record) -> list:
    """The messages of ``record``'s turn in its topic's thread, its task card first, then its answer card."""
    progress = _get(record, "progress")
    return [m for m in (_get(record, "card_message_id") or getattr(progress, "message_id", ""),
                        _get(record, "answer_message_id")) if is_feishu_message_id(m)]


def owner_message(state_dir, record) -> str:
    """The owner's message ``record``'s turn answers: the one it reacts on or started from; for an answer's turn
    ("answer-<token>", no message of its own) the message of the turn that asked, else the question card's
    top-level copy or the card itself; for a turn the butler handed on ("main-<token>", core/butler_opened.py
    HANDED: project_send's to a project's lead, which has no thread for its "你问" to open) the message of the
    butler's turn that handed it on, read from that request's record. '' when there is none."""
    from covey.core import butler_opened
    from covey.core.jobs import find_job_record

    mid = str(_get(record, "reaction_message") or _get(record, "message_id") or "")
    resolved = feishu_reply_id(mid)
    if resolved:
        return resolved
    if butler_opened.handed_on(mid):
        token = mid.removeprefix(butler_opened.HANDED)
        if not token or "/" in token or token.startswith("."):
            return ""
        handed_by = str(butler_opened.by_token(state_dir, token).get("job_key") or "")
        butler_job = find_job_record(Path(state_dir), handed_by) if handed_by else None
        if not butler_job or butler_opened.handed_on(butler_job.get("reaction_message") or butler_job.get("message_id")):
            return ""
        return owner_message(state_dir, butler_job)  # Its own message, or the one its answer's turn asked from.
    token = mid.removeprefix("answer-") if mid.startswith("answer-") else ""
    if not token or "/" in token or token.startswith("."):
        return ""
    question = read_object(Path(state_dir) / "questions" / (token + ".json"))
    asking = find_job_record(Path(state_dir), str(question.get("job_key") or "")) if question.get("job_key") else None
    for found in (str((asking or {}).get("reaction_message") or (asking or {}).get("message_id") or ""),
                  str(question.get("mirror_message_id") or ""), str(question.get("question_message_id") or "")):
        if is_feishu_message_id(found):
            return found
    return ""


def ask_url(state_dir, record, *, topic_id="", at=(), profile=None, fetch=None, log=None) -> str:
    """Where the "你问"/"你答" block of ``record``'s turn opens. A topic's turn (``topic_id``: the topic the block speaks for, a relay's or a
    question copy's, else the record's own): that topic's thread, at ``at`` or the turn's own card or answer when they
    are in it (app/topic_links.py topic_thread_link), else the root's place in the chat. The butler's own turn:
    the owner's message (``owner_message``) at its place in the chat. A fallback and a missing link are each one log
    line (``log``); '' only when nothing could be read."""
    from covey.app.topic_links import topic_thread_link
    from covey.core.butler import is_butler_topic

    chat = str(_get(record, "chat_id") or "")
    topic = str(topic_id or _get(record, "topic_id") or "")
    say = log or (lambda line: None)
    job = f"#{_get(record, 'job_id') or '?'}"
    if topic and not is_butler_topic(topic, chat):
        url, how = topic_thread_link(state_dir, topic, at=[*at, *turn_messages(record)], profile=profile, fetch=fetch)
        if how == "chat":
            say(f"ask link fell back to the chat job={job} topic={topic[:12]}: its root's thread could not be read")
        elif not url:
            say(f"ask link missing job={job} topic={topic[:12]}: neither its thread nor its root could be read")
        return url
    message = owner_message(state_dir, record)
    url = ask_link(state_dir, chat, topic, message, profile, fetch, chat_place=True) if message else ""
    if not url:
        say(f"ask link missing job={job} main thread message={message[-10:] or '-'}: its place could not be read")
    return url


def asked(state_dir, record, *, topic_id="", at=(), profile=None, fetch=None, log=None, doing="answer"):
    """The "你问" block (cards/answer_card.py ask_block) for the job ``record`` (a job record or a job): the owner's
    words that started it (``asked_text`` first: the words he added to a turn that waited for them, app/steer/steering.py
    merge_before_start), when, and the link ``ask_url`` gives (``topic_id``, ``at``, ``log`` as it takes them). An
    answer's turn says "你答" and "question → answer" as its task card's title, the same block with the same link;
    with no link at all it folds out the whole answer instead (answer_block, the question record's words split it,
    ``asked_questions``), so the words are still there. ``doing``: what the speaker did with it (cards/answer_card.py
    ``says``). None without words."""
    from covey.core.turn_words import request_line
    from covey.cards.answer_card import ask_block
    from covey.core.state import epoch_seconds

    def get(name):
        return _get(record, name)
    from covey.core import projects

    def time_of_day():
        at_time = epoch_seconds(get("created_at")) or 0
        if not at_time:  # A job, not its record: when it was taken in.
            timings = get("timings") or {}
            at_time = next((timings[stage] for stage in ("received", "queued", "dispatched", "backend_started")
                            if isinstance(timings.get(stage), (int, float))), 0)
        return time.strftime("%H:%M", time.localtime(at_time)) if at_time else ""

    who = speaker(state_dir, str(topic_id or get("topic_id") or ""), str(get("chat_id") or ""), log)
    picture = avatar(state_dir, str(topic_id or get("topic_id") or ""), str(get("chat_id") or ""), profile, log) if who else ""
    if projects.own_message(str(get("message_id") or "")) or collab.own_message(str(get("message_id") or "")):
        # A project's lead woken by the Bridge or handed the butler's words: the owner asked nothing here; link its
        # speaker row to the 专项卡 when available so tapping the header jumps straight to the project card.
        card_url = ""
        if projects.own_message(str(get("message_id") or "")):
            from covey.app.topic_links import link_for
            lead_id = str(topic_id or get("topic_id") or "")
            record_obj = projects.lead_record(state_dir, lead_id, str(get("chat_id") or ""))
            card_mid = projects.card_message(record_obj) if record_obj else ""
            if lead_id and card_mid:
                try:
                    card_url = link_for(state_dir, lead_id, card=card_mid, profile=profile)
                except (OSError, ValueError, RuntimeError):
                    card_url = ""
        return ask_block("", at=time_of_day(), url=card_url, who=who, doing="report", avatar=picture)
    text = str(get("user_text") or "")
    answer = text.lstrip().startswith(ANSWER_HEADING)
    words = " ".join(str(get("asked_text") or "").split())
    full = str(get("asked_text") or "").strip()
    parts = []
    if answer:
        from covey.app.answers import answer_parts

        try:  # The questions and his answers, for the fold that shows them whole (cards/answer_card.py words_fold).
            parts = answer_parts(text, asked_questions(state_dir, str(get("message_id") or "")))
        except Exception as exc:  # noqa: BLE001 - the line without its fold's parts
            if log is not None:
                log(f"answer parts unavailable job=#{get('job_id') or '?'}: {type(exc).__name__}")
    if answer and not words:
        # What was asked and answered, as its task card's title (app/answers.py answer_title, the job's ``title``):
        # the first line is the question's (ACCEPT-330 read "你答 / 验收：确认结束吗？" without its 确认).
        from covey.app.answers import shown_answer_title

        words = " ".join(str(get("title") or "").split()) or shown_answer_title(text)
    if not words and not answer:
        # A turn the butler handed over: the owner's words it quotes, not the Bridge's note before them.
        from covey.app.butler.butler_handoff import quoted_words
        from covey.core.attachments import message_words

        full = quoted_words(text) or message_words(text)
        words = request_line(full)
    words = words or request_line(text)
    when = time_of_day()
    try:
        url = ask_url(state_dir, record, topic_id=topic_id, at=at, profile=profile, fetch=fetch, log=log)
    except Exception as exc:  # noqa: BLE001 - the block without its link, said
        if log is not None:
            log(f"ask link failed job=#{get('job_id') or '?'}: {type(exc).__name__}")
        url = ""
    added = str(get("asked_text") or "").strip()
    parts = [*parts, *([("heading", "另外说的"), ("note", added)] if added and answer else [])]
    # An answer the card gave by itself (app/answers.py continuation_source: answer_for, asserted by the Bridge) was not the
    # owner's: 夜间自动推进 or 忙碌托管自动推进, as the mode the question was stamped in says (core/night_auto_advance.py words).
    source = turn_source.of(record)
    auto = (answer and isinstance(source, dict) and source.get("kind") == turn_source.ANSWER_FOR
            and source.get("asserted_by") == turn_source.PARTY_BRIDGE)
    if auto:
        from covey.core import night_auto_advance

        verb = night_auto_advance.words(question_record(state_dir, str(get("message_id") or "")))
    else:
        verb = "你答" if answer else "你问"
    if answer and not url and not who:  # Nowhere to open and no row to carry it: the block folds out the answer.
        from covey.cards.answer_card import answer_block

        return answer_block(parts, words, verb=verb, at=when)
    from covey.cards.ui import alongside_words

    return ask_block(words, verb=verb, at=when, url=url, who=who, doing=doing, avatar=picture,
                     full=full, parts=parts, alongside=alongside_words(get("parallel_with")))


def speaker(state_dir, topic_id, chat_id, log=None) -> str:
    """Who speaks for ``topic_id`` on a message at ``chat_id``'s top level (core/board_read.py speaker_of); '' when it
    cannot be told. Never raises."""
    if not topic_id or not chat_id:
        return ""
    try:
        from covey.core.board_read import speaker_of

        return speaker_of(state_dir, topic_id, chat_id)
    except Exception as exc:  # noqa: BLE001 - the block without its speaker
        if log is not None:
            log(f"speaker unavailable topic={topic_id[:12]}: {type(exc).__name__}")
        return ""


def avatar(state_dir, topic_id, chat_id, profile=None, log=None) -> str:
    """The image key of the speaker's picture (core/board_read.py avatar_of, feishu/avatars.py image_key: uploaded the
    first time); '' when it cannot be told or uploaded, the card then has the speaker's name alone. Never raises; makes a
    call of its own, so never under a record's lock."""
    if not topic_id or not chat_id:
        return ""
    try:
        from covey.core.board_read import avatar_of
        from covey.feishu.avatars import image_key

        name = avatar_of(state_dir, topic_id, chat_id)
        return image_key(state_dir, profile, name, log) if name else ""
    except Exception as exc:  # noqa: BLE001 - the card without its picture
        if log is not None:
            log(f"avatar unavailable topic={topic_id[:12]}: {type(exc).__name__}")
        return ""


def question_record(state_dir, message_id) -> dict:
    """The question record an answer's turn ``message_id`` ("answer-<token>", app/questions/questions.py
    _queue_continuation) answered; {} when there is none or it cannot be read."""
    from covey.core.state import read_object

    token = message_id.removeprefix("answer-") if message_id.startswith("answer-") else ""
    if not token or "/" in token or token.startswith("."):
        return {}
    return read_object(Path(state_dir) / "questions" / (token + ".json"))


def asked_questions(state_dir, message_id) -> list:
    """The questions' words of the question record an answer's turn ``message_id`` answered (question_record), in order;
    [] when it cannot be read."""
    questions = question_record(state_dir, message_id).get("questions")
    return [str(q.get("question") or "") for q in questions if isinstance(q, dict)] if isinstance(questions, list) else []


def ledger_of(state_dir, record, voice) -> dict | None:
    path = Path(state_dir) / "artifact-drive" / (voice.safe_key(record["key"]) + ".json")
    return read_json(path) if path.exists() else None


def register(state_dir, key, where, message_id, built, status=None):
    """A card ``built`` (with a 产物 panel drawn at the ledger's ``status``) sent as ``message_id``."""
    if not message_id or not built:
        return
    path = record_path(state_dir, key)
    with resource_lock("answer-cards", str(path)):
        saved = read_object(path)
        cards = [entry for entry in saved.get("cards") or [] if entry.get("message_id") != message_id]
        cards.append({"where": where, "message_id": message_id, "card": built, "status": status})
        write_json(path, {**saved, "schema_version": SCHEMA, "job_key": key, "cards": cards}, ensure_ascii=False)


def register_copy(state_dir, key, message_id, token, status=None):
    """The top-level copy ``message_id`` of the question ``token``, drawn with the job ``key``'s 产物 at the
    ledger's ``status``: a 重新上传 there takes the answer cards' path (``clicked``), and ``copies`` finds it."""
    if not message_id or not token:
        return
    path = record_path(state_dir, key)
    with resource_lock("answer-cards", str(path)):
        saved = read_object(path)
        listed = {"where": COPY, "message_id": message_id, "token": token, "status": status}
        if listed in (saved.get("cards") or []):
            return  # Listed as it is (every repaint of the copy comes here): nothing to write.
        cards = [entry for entry in saved.get("cards") or [] if entry.get("message_id") != message_id]
        cards.append(listed)
        write_json(path, {**saved, "schema_version": SCHEMA, "job_key": key, "cards": cards}, ensure_ascii=False)


def copies(state_dir, key, status, *, force=False) -> list:
    """The question tokens of the job ``key``'s top-level copies whose 产物 say other than ``status`` (``force``:
    every one)."""
    return [str(entry["token"]) for entry in read_object(record_path(state_dir, key)).get("cards") or ()
            if entry.get("where") == COPY and entry.get("token") and (force or entry.get("status") != status)]


def kept_card(state_dir, key, message_id) -> dict | None:
    """The card the job ``key``'s answer card ``message_id`` was last written with, as kept here; None when it is not
    kept (a question's copy keeps none)."""
    for entry in read_object(record_path(state_dir, key)).get("cards") or ():
        if entry.get("message_id") == message_id and isinstance(entry.get("card"), dict):
            return copy.deepcopy(entry["card"])
    return None


def keep_card(state_dir, key, message_id, built) -> None:
    """``built``, written to the job ``key``'s answer card ``message_id`` by another (app/clicks/fold_close.py), kept as its card,
    so the next 产物 or memory write starts from it."""
    path = record_path(state_dir, key)
    with resource_lock("answer-cards", str(path)):
        saved = read_object(path)
        entries = [entry for entry in saved.get("cards") or () if entry.get("message_id") == message_id]
        if not entries:
            return
        for entry in entries:
            entry["card"] = built
        write_json(path, saved, ensure_ascii=False)


def holds_files(state_dir, key) -> bool:
    """Whether an answer card of the job ``key`` shows its 产物 (the task card then does not)."""
    return any(entry.get("where") in ("answer", "tail") for entry in read_object(record_path(state_dir, key)).get("cards") or ())


def pause(seconds) -> None:
    """The wait before a refused write is tried again (``patched``)."""
    time.sleep(seconds)


def too_frequent(failure) -> bool:
    """Whether Feishu refused a call as too frequent (transport.py ``last_failure``): rate limited, or 230020/230429."""
    return getattr(failure, "category", "") == "rate_limited" or str(getattr(failure, "code", "") or "") in TOO_FREQUENT


def patched(messenger, profile, message_id, built) -> bool:
    """IM card patch via ``deliver_card``, tried again after each of PATCH_WAITS while Feishu refuses it as too frequent.
    Any other failure is not tried again. Whether the card took it."""
    for wait in (*PATCH_WAITS, None):
        res = deliver_card(messenger, CardWriteOp.PATCH, profile, message_id=message_id, card=built)
        if res.ok:
            return True
        if wait is None or not too_frequent(res.failure):
            return False
        pause(wait)
    return False


def refresh(state_dir, profile, messenger, key, panel, status, log, *, force=False):
    """Put ``panel``, the 产物 panel of the job ``key`` as its upload's ledger has it (``status``), on each of its
    answer cards that shows another (``force``: on every one, after a 重新上传 click); the cards written."""
    path = record_path(state_dir, key)
    if panel is None:
        return 0
    with resource_lock("answer-cards", str(path)):
        entries = [dict(entry) for entry in read_object(path).get("cards") or []]
    written = 0
    for entry in entries:
        if entry.get("where") == COPY or (not force and entry.get("status") == status):
            continue  # A question's copy is repainted by its question (``copies``).
        built = entry.get("card")
        if not isinstance(built, dict) or not replace_element(built, ARTIFACTS_ID, panel):
            continue
        if patched(messenger, profile, entry["message_id"], built):
            written += 1
            with resource_lock("answer-cards", str(path)):
                saved = read_object(path)
                for kept in saved.get("cards") or []:
                    if kept.get("message_id") == entry["message_id"]:
                        kept.update(card=built, status=status)
                write_json(path, saved, ensure_ascii=False)
        else:
            log(f"answer card 产物 not updated job={key[-10:]} where={entry.get('where')}")
    return written


def put_memory(state_dir, profile, messenger, key, element, log, answer_message_id="") -> int:
    """The memory lines ``element`` (cards/answer_card.py memory_element, COVEY_MEMORY=1) put at the bottom of each of the job
    ``key``'s answer cards, or in place of the ones there from before; the cards written. Never raises.

    An answer card that shows no 产物 is not listed (see above): ``answer_message_id`` (the job record's) is then written
    from the card as it went out (the record's ``outgoing``, app/turns/saved_send.py keep), each time from that card, so a
    redraw (不对) gives the same card with the new lines. An answer that went on several cards, or whose 产物 and
    输入/输出 followed it on a small card (the outgoing's ``pages``, ``tail``), has the card carrying them listed
    (app/turns/saved_send.py send_saved): the lines go there alone."""
    path = record_path(state_dir, key)
    written = 0
    try:
        with resource_lock("answer-cards", str(path)):
            saved = read_object(path)
            entries = [dict(entry) for entry in saved.get("cards") or []]
            sent = saved.get("outgoing") if isinstance(saved.get("outgoing"), dict) else {}
            if (answer_message_id and isinstance(sent.get("answer"), dict) and not sent.get("pages") and not sent.get("tail")
                    and not any(entry.get("message_id") == answer_message_id for entry in entries)):
                entries.append({"where": "answer", "message_id": answer_message_id, "card": copy.deepcopy(sent["answer"])})
        for entry in entries:
            built = entry.get("card")
            if entry.get("where") == COPY or not isinstance(built, dict):
                continue
            if not replace_element(built, MEMORY_ID, element):
                # At the bottom, over a relay's last line saying where a reply goes (cards/relay_card.py HINT_ID).
                elements = built.setdefault("body", {}).setdefault("elements", [])
                hinted = bool(elements) and isinstance(elements[-1], dict) and elements[-1].get("element_id") == HINT_ID
                elements.insert(len(elements) - 1 if hinted else len(elements), element)
            if deliver_card(messenger, CardWriteOp.PATCH, profile, message_id=entry["message_id"], card=built).ok:
                written += 1
                with resource_lock("answer-cards", str(path)):
                    saved = read_object(path)
                    for kept in saved.get("cards") or []:
                        if kept.get("message_id") == entry["message_id"]:
                            kept.update(card=built)
                    write_json(path, saved, ensure_ascii=False)
            else:
                log(f"answer card memory lines not written job={key[-10:]} where={entry.get('where')}")
    except Exception as exc:  # noqa: BLE001 - the memory is noted whether or not the card says so
        log(f"answer card memory lines failed: {type(exc).__name__}")
    return written


def clicked(state_dir, key, message_id) -> bool:
    """Whether ``message_id`` is one of the job ``key``'s answer cards or a question's top-level copy showing its
    产物 (a 重新上传 there redraws them, not the task card)."""
    return any(entry.get("message_id") == message_id for entry in read_object(record_path(state_dir, key)).get("cards") or ())


def saved_answer_pages(ctx, job_id, status, reply, text, tail=(), head=(), bare=False, *, link=None, finish=None):
    """``saved_answer_card``'s card over as many cards as it takes (cards/pages.py answer_pages), for a reply too large
    for one: the same preview on each, with which of them it is; ``link`` and ``finish`` as answer_pages takes them."""
    from covey.cards.pages import answer_pages

    lead = answer_lead(reply.text) if text.endswith(reply.text) else (answer_lead(text) or answer_lead(reply.text))
    label = topic_label(ctx.state_dir, ctx.topic_id) or f"#{job_id}"
    return answer_pages(optimize_markdown(text, step_headings=False),
                        bare_answer_summary(status, lead) if bare else answer_summary(label, status, lead), tail, head,
                        link=link, finish=finish)


def saved_answer_card(ctx, job_id, status, reply, text, tail=(), head=(), bare=False):
    """The card a saved reply goes out as (Messenger.send_message's ``card``): ``text``, the reply as it is
    delivered, in lark-cli's Markdown style but with its headings' levels kept (``answer_card`` bolds the
    small ones), and the chat list's preview "✅ T34 · lead" (``answer_summary``; the task card's names the time). Made
    of the saved reply, the topic and the turn's status alone, so each retry sends the same card under the
    same key. ``bare``: a butler turn that sent no card (app/butler/quiet_delivery.py QuietDelivery.bare), previewed without its task number
    (cards/review.py bare_answer_summary)."""
    lead = answer_lead(reply.text) if text.endswith(reply.text) else (answer_lead(text) or answer_lead(reply.text))
    label = topic_label(ctx.state_dir, ctx.topic_id) or f"#{job_id}"
    return answer_card(optimize_markdown(text, step_headings=False),
                       bare_answer_summary(status, lead) if bare else answer_summary(label, status, lead), tail, head)
