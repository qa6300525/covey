"""Main/side lane resolution, owner-initiated turn detection, quiet-window DM gating, and turn context notes."""
from __future__ import annotations

from pathlib import Path

from covey.core import butler, butler_opened, lanes, night_auto_advance, projects, revisits, turn_source
from covey.core.jobs import find_job_record, job_field
from covey.core.state import read_object
from covey.core.topics import set_topic_lane, topic_lane

_OWNER_INTERACTIVE_PREFIXES = ("note-", "ask-", "triage-fix-", "edit-", "requeue-", "feishu-recover-")
_NON_FEISHU_ANSWER_PREFIXES = ("web-", "main-", "lead-", "night-auto-")
_BACKGROUND_PREFIXES = (projects.WAKE_PREFIX, revisits.PREFIX, "collab-")


def effective_topic_lane(state_dir, topic_id: str) -> str:
    """Resolve the effective lane (``'main'`` or ``'side'``) for ``topic_id``.

    Project member/lead topics follow their project's persisted lane when set (so switching a project's lane takes
    effect immediately across all its topics); otherwise fall back to ``topic.json['lane']`` and finally ``'side'``.
    """
    tid = str(topic_id or "")
    if not tid:
        return lanes.SIDE
    state = Path(state_dir)
    found = projects.topic_project(state, tid)
    if found is not None:
        record = projects.read_record(state, found.id)
        project_lane = projects.lane_of(record)
        if project_lane:
            return project_lane
    return topic_lane(state, tid) or lanes.SIDE


def sync_project_topics_lane(state_dir, record: dict | None, lane: str) -> int:
    """Propagate ``lane`` into the ``topic.json`` of ``record``'s member and lead topics. Returns updated count."""
    if not isinstance(record, dict):
        return 0
    norm = lanes.normalize(lane)
    if not norm:
        return 0
    state = Path(state_dir)
    tids = []
    lead_tid = str(record.get("lead_topic_id") or "")
    if lead_tid:
        tids.append(lead_tid)
    for tid in record.get("threads") or ():
        s = str(tid or "")
        if s and s not in tids:
            tids.append(s)
    updated = 0
    for tid in tids:
        try:
            if set_topic_lane(state, tid, norm):
                updated += 1
        except (OSError, ValueError):
            continue
    return updated


def _is_feishu_owner_answer(state_dir: Path, token: str) -> bool:
    """Whether ``answer-<token>`` came from a direct Feishu owner interaction (card click / reply).

    Triage-answered/in-flight-lead questions and non-Feishu (``web-`` / ``main-`` / ``lead-``) submissions
    return False immediately based on persisted ``answer_event`` / triage state so they stay quiet in
    Feishu during the side-lane quiet window.
    """
    if not token:
        return False
    question = read_object(state_dir / "questions" / f"{token}.json")
    triage = question.get("triage")
    if isinstance(triage, dict):
        if str(triage.get("state") or "") == "answered":
            return False
        if triage.get("answering"):
            return False
    answer_event = str(question.get("answer_event") or "")
    if answer_event.startswith(_NON_FEISHU_ANSWER_PREFIXES):
        return False
    if str(question.get("response_kind") or "") == night_auto_advance.KIND:
        return False
    answer_by = question.get("answer_by")
    if isinstance(answer_by, dict):
        party = str(answer_by.get("party") or "")
        channel = str(answer_by.get("channel") or "")
        if (party and party != turn_source.PARTY_OWNER) or channel in ("auto", "web"):
            return False
    return True


def _origin_message(state_dir: Path, job) -> str:
    """Trace retry chains (up to 5 hops) to recover the originating message_id of ``job``."""
    from covey.app.butler.relay_targets import origin_message

    mid = origin_message(state_dir, job)
    if mid:
        return str(mid)
    return str(job_field(job, "reaction_message") or job_field(job, "message_id") or "")


def _parent_job_by_key(state_dir: Path, job_key: str):
    key = str(job_key or "")
    if not key:
        return None
    # job_key format is "<message_id>#<job_id>" or "<message_id>"
    mid = key.split("#", 1)[0]
    return find_job_record(state_dir, mid) if mid else None


def owner_initiated_turn(state_dir, job, *, access=None, _depth: int = 0) -> bool:
    """Whether ``job`` was actively initiated by the owner directly in Feishu in this turn (Feishu DM/topic
    message, Feishu card answer/interactive follow-up, Feishu handover, or a Feishu-DM butler dispatch).

    Web-initiated turns (``web-``, ``recover-``, web answers/handovers), project-lead dispatched subtopics
    (``main-`` from non-butler-root parents), and background/scheduled/lead-wake/collab/council turns return False.
    """
    if job is None or _depth > 3:
        return False
    state = Path(state_dir)
    source = turn_source.kind(job)
    if source in (turn_source.ASK, turn_source.REPLY, turn_source.COUNCIL_SYNTH, turn_source.ANSWER_FOR):
        return False
    if source == turn_source.HANDOVER:
        origin = turn_source.origin(job)
        origin_mid = str((origin or {}).get("message_id") or "")
        return origin_mid.startswith("om_")

    mid = _origin_message(state, job)
    if not mid:
        return False
    if mid.startswith(_BACKGROUND_PREFIXES):
        return False

    chat_id = str(job_field(job, "chat_id") or "")
    sender_id = str(job_field(job, "sender_id") or "")
    if mid.startswith("om_"):
        if access is not None:
            return bool(access.owner_turn(chat_id, sender_id))
        return True
    if mid.startswith("answer-"):
        token = mid[len("answer-"):]
        return _is_feishu_owner_answer(state, token)
    if mid.startswith(_OWNER_INTERACTIVE_PREFIXES):
        return True
    if mid.startswith("main-"):
        token = mid[len("main-"):]
        opened = butler_opened.by_token(state, token) if token else None
        parent_key = str((opened or {}).get("job_key") or "")
        if not parent_key:
            return False
        parent = _parent_job_by_key(state, parent_key)
        if not parent:
            return False
        parent_topic = str(job_field(parent, "topic_id") or "")
        parent_chat = str(job_field(parent, "chat_id") or chat_id)
        # Project-lead dispatched subtopics are always quiet; only a direct Feishu DM to the butler root
        # propagates owner-initiated status to its immediate dispatch.
        if not butler.is_butler_root(parent_topic, parent_chat):
            return False
        return owner_initiated_turn(state, parent, access=access, _depth=_depth + 1)
    return False


def should_suppress_dm(state_dir, job=None, *, topic_id: str = "", access=None, now=None) -> bool:
    """Whether proactive DM / top-level notifications for this turn/topic should be suppressed.

    Returns True only when ALL hold:
    1. ``COVEY_SIDE_QUIET`` is enabled and ``now`` is inside the configured weekday quiet window;
    2. the target topic's effective lane is ``'side'`` (the butler root topic itself is exempt, except when
       running a ``turn_source.HANDOVER`` turn, which follows its origin topic's effective lane);
    3. the turn was NOT actively initiated by the owner directly in Feishu in this turn.
    """
    if not lanes.in_quiet_window(now, state_dir=state_dir):
        return False
    tid = str(topic_id or (job_field(job, "topic_id") if job is not None else "") or "")
    if not tid:
        return False
    chat_id = str(job_field(job, "chat_id") if job is not None else "")
    lane_tid = tid
    if butler.is_butler_root(tid, chat_id):
        if job is None or turn_source.kind(job) != turn_source.HANDOVER:
            return False
        origin = turn_source.origin(job)
        origin_tid = str((origin or {}).get("topic") or (origin or {}).get("topic_id") or "")
        if not origin_tid:
            return False
        lane_tid = origin_tid
    if effective_topic_lane(state_dir, lane_tid) == lanes.MAIN:
        return False
    if job is not None and owner_initiated_turn(state_dir, job, access=access):
        return False
    return True


def should_suppress_project_dm(state_dir, record: dict | None, *, now=None) -> bool:
    """Whether project-level proactive DM notifications (e.g. pause ask cards) should be suppressed."""
    if not lanes.in_quiet_window(now, state_dir=state_dir):
        return False
    return projects.effective_lane(record) == lanes.SIDE


def should_suppress_busy_autonomy(state_dir, *, topic_id: str = "", chat_id: str = "", now=None) -> bool:
    """Whether side-lane weekday quiet window takes precedence over 忙碌托管.

    Returns True only when ``COVEY_SIDE_QUIET`` is enabled, ``now`` is inside the weekday quiet window
    (default 09:30–18:30), and the target non-butler topic's effective lane is ``'side'``.
    """
    if not lanes.in_quiet_window(now, state_dir=state_dir):
        return False
    tid = str(topic_id or "")
    if not tid or butler.is_butler_root(tid, str(chat_id or "")):
        return False
    return effective_topic_lane(state_dir, tid) == lanes.SIDE


def turn_lane_note(state_dir, topic_id: str, *, chat_id: str = "") -> str:
    """Per-turn context note injecting the current topic's lane (``主线`` / ``副线``).

    Returns ``''`` when ``COVEY_SIDE_QUIET`` is off (preserving zero behaviour change by default).
    """
    if not lanes.enabled():
        return ""
    tid = str(topic_id or "")
    if not tid or butler.is_butler_root(tid, str(chat_id or "")):
        return ""
    lane = effective_topic_lane(state_dir, tid)
    window = lanes.quiet_hours_text(state_dir=state_dir)
    if lane == lanes.MAIN:
        return (
            f"\n\n当前话题赛道：主线（{lanes.MAIN}）。"
            f"工作日静默时段（{window}）内主线照常推送提醒与问题卡。"
        )
    return (
        f"\n\n当前话题赛道：副线（{lanes.SIDE}）。"
        f"请遵守单步收尾、不主动催促拍板、不自动连续扩跑多轮；"
        f"工作日静默时段（{window}）内仅飞书直聊本轮放行，网页操作、负责人派出的子话题及后台完成/提问仅在话题内落盘静默等待，不外推私聊打扰。"
    )
