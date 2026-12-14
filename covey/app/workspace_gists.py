"""What a new topic reads of the workspace's recent topics (COVEY_WORKSPACE_GISTS=N, off unset): the 话题要点
(core/topic_gist.py) of the last N other topics of the same workspace in the same chat, so a new topic knows what the
workspace was busy with lately (the conclusions of the topics before do not come back otherwise). For app/runs.py: only a
new session's rules carry the block (app/prompts.py workspace_gists_block), never a resumed turn's reminder, so the rules
of a session do not change under it.

Who reads what: only the owner's own turn (``owner_turn``) in an ordinary topic (not the butler's, which has its own
snapshot; not a 代答 topic); only topics of the same chat (a group's topic never reads the private chat's, nor the other
way); a topic with redaction on (or whose setting cannot be read) is read only by one with it on. A topic without a gist
is skipped (gists are written while 整理专项 is on, COVEY_PROJECT_TIDY). The topics are the ones with a job of the
workspace within DAYS, newest first; each gist is cut to its essence and goal. Nothing is written; nothing raises into
the turn.
"""
from __future__ import annotations

import time

from covey.app.prompts import workspace_gists_block
from covey.core import env as cenv
from covey.core import topic_gist
from covey.core.butler import is_butler_topic
from covey.core.collab import is_channel
from covey.core.jobs import jobs_dir, select_job_records
from covey.core.redaction import topic_redaction
from covey.core.state import epoch_seconds
from covey.core.store import directory_store
from covey.core.text import cut
from covey.core.topics import label_title, proxy_topic

ENV = "COVEY_WORKSPACE_GISTS"
MAX = 10  # The most topics one block may carry.
DAYS = 14  # Topics with a job of the workspace within this many days.
ESSENCE, GOAL = 80, 100  # Characters of each topic's essence and goal in the block.


def count(environ=None) -> int:
    """How many recent topics a new topic carries: COVEY_WORKSPACE_GISTS as a whole number from 1 to MAX; 0 (off)
    unset, 0, or anything else."""
    raw = str(cenv.get(ENV, "", environ) or "").strip()
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= MAX else 0


def _redacted(state_dir, topic_id) -> bool:
    try:
        return bool(topic_redaction(state_dir, topic_id))
    except ValueError:
        return True


def recent(state_dir, chat, workspace, topic_id, limit, *, redacted=False, now=None) -> list:
    """[(topic, gist)] of the last ``limit`` other topics of ``workspace`` in ``chat`` that have a gist, newest first;
    a redacting one only when ``redacted``."""
    now = time.time() if now is None else now
    since = now - DAYS * 86400

    # Fast path: use CARRIED workspace_name + updated_at from .index so new runners never load thousands of full jobs.
    store = directory_store(jobs_dir(state_dir))
    indexed = store.indexed_fields(chat_id=chat)
    ranked_topics: list[tuple[float, int, str]] = []
    legacy_missing_ws = False
    for _, fields in indexed:
        tid = str(fields.get("topic_id") or "")
        if not tid or tid == topic_id:
            continue
        at = epoch_seconds(fields.get("updated_at"))
        if at is not None and at < since:
            continue
        if "workspace_name" not in fields:
            legacy_missing_ws = True
            continue
        if fields.get("workspace_name") == workspace:
            jid = int(fields.get("job_id") or 0) if str(fields.get("job_id") or "").isdigit() else 0
            ranked_topics.append((at or 0.0, jid, tid))

    if legacy_missing_ws:
        def fresh(fields):
            ws = fields.get("workspace_name")
            if ws is not None and ws != workspace:
                return False
            if fields.get("topic_id") in ("", None, topic_id):
                return False
            at = epoch_seconds(fields.get("updated_at"))
            return at is None or at >= since

        records = select_job_records(
            state_dir,
            lambda record: (record.get("workspace_name") == workspace
                            and record.get("topic_id") not in ("", None, topic_id)),
            chat_id=chat,
            narrow=fresh,
            columns=("topic_id", "workspace_name", "updated_at", "created_at", "job_id"),
        )
        candidate_topics = [str(r.get("topic_id") or "") for r in records]
    else:
        ranked_topics.sort(key=lambda item: (item[0], item[1]), reverse=True)
        candidate_topics = [tid for _, _, tid in ranked_topics]

    found, seen = [], set()
    for topic in candidate_topics:
        if not topic or topic in seen:
            continue
        seen.add(topic)
        if is_butler_topic(topic, chat) or is_channel(topic) or (_redacted(state_dir, topic) and not redacted):
            continue
        gist = topic_gist.gist_of(topic_gist.read(state_dir, topic))
        if gist:
            found.append((topic, gist))
            if len(found) >= limit:
                break
    return found


def lines(state_dir, found) -> list:
    """One line a topic: ``- T12「标题」：本质；现在的目标：…``."""
    rows = []
    for topic, gist in found:
        label, title = label_title(state_dir, topic)
        name = label + (f"「{cut(title, 30)}」" if title else "") or "一个话题"
        goal = f"；现在的目标：{cut(gist['goal'], GOAL)}" if gist.get("goal") else ""
        rows.append(f"- {name}：{cut(gist['essence'], ESSENCE)}{goal}")
    return rows


def block(ctx, job, *, owner_turn) -> str:
    """The block of a new session's rules for ``job`` (''): COVEY_WORKSPACE_GISTS on, the owner's own turn in an
    ordinary topic with a workspace, and gists to say."""
    try:
        limit = count()
        topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
        chat = str(getattr(job, "chat_id", "") or "")
        if (not limit or job is None or not ctx.workspace_name or not chat or proxy_topic(ctx)
                or is_butler_topic(topic_id, chat) or not owner_turn()):
            return ""
        found = recent(ctx.state_dir, chat, ctx.workspace_name, topic_id, limit,
                       redacted=_redacted(ctx.state_dir, topic_id))
        return workspace_gists_block(ctx.workspace_name, lines(ctx.state_dir, found))
    except (OSError, ValueError):  # the turn goes on without it
        return ""
