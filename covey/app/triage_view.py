"""The questions held for a project's lead, as the lead reads them (app/triage.py is the rest of the question triage; it imports this,
and app/project_lead.py puts ``pack_block`` in the lead's 专项状态)."""
from __future__ import annotations

import time
from pathlib import Path

from covey.core import board_read, memory, project_memory, projects, triage, turn_source
from covey.core.jobs import topic_job_records
from covey.core.state import epoch_seconds
from covey.core.text import cut
from covey.core.store import directory_store
from covey.core.topics import topic_label

_CONFIRMED_DELIVERY_STATES = frozenset({"delivered", "queued", "running", "done"})


def immutable_done_at(job) -> float:
    """Immutable completion epoch for a ``done`` job record; NEVER falls back to mutable ``updated_at``
    (which metadata backfills such as ``delivery_page`` refresh)."""
    if not isinstance(job, dict) or job.get("status") != "done":
        return 0.0
    timings = board_read.timings_of(job)
    for stage in ("execution_finished", "delivered"):
        val = timings.get(stage)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
    for field in ("execution_finished_at", "completed_at", "ended_at"):
        val = job.get(field)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
        if isinstance(val, str) and val.strip():
            parsed = epoch_seconds(val)
            if parsed and parsed > 0:
                return float(parsed)
    return 0.0


def last_done_at(state_dir, topic_id) -> float:
    """Immutable completion epoch of the latest cleanly finished (``done``) turn for ``topic_id``, or 0.0."""
    topic = str(topic_id or "")
    if not state_dir or not topic:
        return 0.0
    latest = 0.0
    for job in topic_job_records(Path(state_dir), topic):
        at = immutable_done_at(job)
        if at > latest:
            latest = at
    return latest


def _confirmed_bounce_question(row) -> bool:
    """Whether ``row`` is a confirmed lead bounce whose count has not yet been flushed into ``bounce_streaks``."""
    if not isinstance(row, dict) or row.get("steward"):
        return False
    if row.get("status") != "answered":
        return False
    if row.get("delivery_cancelled") is True or row.get("delivery_state") == "cancelled":
        return False
    ds = str(row.get("delivery_state") or "")
    if ds == "awaiting_ack":
        return False
    if row.get("native_live_question") is True and ds not in _CONFIRMED_DELIVERY_STATES:
        return False
    if ds and ds not in _CONFIRMED_DELIVERY_STATES:
        return False
    tri = triage.of(row)
    state = tri.get("state")
    if state == triage.BOUNCED and tri.get("ledger_pending"):
        return True
    return state == triage.HELD and tri.get("action") == "bounce" and bool(tri.get("answering"))


def _bounce_row_at(row) -> float:
    tri = triage.of(row)
    for val in (tri.get("ledger_at"), tri.get("at"), row.get("answered_at"), tri.get("answering"), row.get("created_at")):
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
        if isinstance(val, str) and val.strip():
            parsed = epoch_seconds(val)
            if parsed and parsed > 0:
                return float(parsed)
    return 0.0


def pending_ledger_questions(state_dir, topics=None) -> list:
    """[(path, record)] of questions whose triage settlement still needs durable flush into the project record."""
    rows = [(path, row) for path, row in directory_store(Path(state_dir) / "questions").query()
            if triage.of(row).get("ledger_pending")]
    rows = [row for row in rows if topics is None or row[1].get("topic_id") in topics]
    return sorted(rows, key=lambda row: row[1].get("created_at") or 0)


def consecutive_bounces(state_dir, project, topic_id) -> int:
    """Consecutive bounces for ``topic_id`` in ``project`` since its last reset event or cleanly finished (``done``)
    turn. Reads the persistent per-topic ``bounce_streaks`` counter first (independent of the rolling 40-row display
    list ``triage``), falls back to ``triage`` only for legacy project records without an entry, and always includes
    distinct confirmed-but-unflushed bounce tokens on disk so a transient project-write OSError never allows over-limit
    bounces."""
    topic = str(topic_id or "")
    if not topic or not isinstance(project, dict):
        return 0
    pid = str(project.get("id") or "")
    done_at = last_done_at(state_dir, topic)
    streaks = project.get("bounce_streaks")
    counted_tokens: set[str] = set()
    reset_at = 0.0
    if isinstance(streaks, dict) and topic in streaks:
        entry = streaks.get(topic)
        if isinstance(entry, dict):
            base_count = int(entry.get("count") or 0)
            streak_at = float(entry.get("at") or 0.0)
            if base_count <= 0:
                base_count = 0
                reset_at = streak_at
            elif done_at and streak_at and streak_at < done_at:
                base_count = 0
            else:
                for tok in entry.get("tokens") or ():
                    if tok:
                        counted_tokens.add(str(tok))
                if entry.get("last_token"):
                    counted_tokens.add(str(entry["last_token"]))
        else:
            base_count = 0
    else:
        rows = project.get("triage") if isinstance(project.get("triage"), list) else []
        base_count = 0
        for row in reversed(rows):
            if not isinstance(row, dict) or str(row.get("topic") or "") != topic:
                continue
            row_at = float(row.get("at") or 0.0)
            if row.get("kind") != "bounced":
                reset_at = max(reset_at, row_at)
                break
            if done_at and row_at and row_at < done_at:
                break
            base_count += 1
            if row.get("token"):
                counted_tokens.add(str(row["token"]))
    if state_dir:
        cutoff = max(done_at, reset_at)
        extra_tokens: set[str] = set()
        for _, row in directory_store(Path(state_dir) / "questions").query(topic_id=topic):
            if not _confirmed_bounce_question(row):
                continue
            tri = triage.of(row)
            if pid and tri.get("project") and str(tri.get("project")) != pid:
                continue
            tok = str(row.get("token") or "")
            if not tok or tok in counted_tokens or tok in extra_tokens:
                continue
            row_at = _bounce_row_at(row)
            if cutoff and row_at and row_at < cutoff:
                continue
            extra_tokens.add(tok)
        base_count += len(extra_tokens)
    return base_count


def held_questions(state_dir, topics=None) -> list:
    """[(path, record)] of the held questions (of the topics ``topics`` when given), oldest first."""
    rows = [(path, row) for path, row in directory_store(Path(state_dir) / "questions").query(status="pending") if triage.held(row)]
    rows = [row for row in rows if topics is None or row[1].get("topic_id") in topics]
    return sorted(rows, key=lambda row: row[1].get("created_at") or 0)


def lead_held(state_dir) -> list:
    """[(path, record)] of the questions whose triage is still ``held`` in any status (a lead's answer that left ``pending`` is one:
    the sweep settles it), oldest first."""
    rows = [(path, row) for path, row in directory_store(Path(state_dir) / "questions").query() if triage.state(row) == triage.HELD]
    return sorted(rows, key=lambda row: row[1].get("created_at") or 0)


def question_lines(record) -> list:
    """What the lead reads of a held question: each question's id, text and options."""
    lines = []
    for question in record.get("questions") or ():
        options = " / ".join(str(o.get("label")) for o in question.get("options") or () if isinstance(o, dict))
        lines.append(f"[{question.get('id')}] {question.get('question')}（{'可多选' if question.get('multiple') else '单选'}）选项：{options}")
    return lines


def review_block(state_dir, project, owner_words) -> str:
    lines, seen = [], set()
    for _, row in held_questions(state_dir):
        owner = row.get("steward")
        if not owner or owner["id"] != project["id"] or triage.of(row).get("answering"):
            continue
        pid = owner["project_key"]
        if pid not in project["coordinating"] or triage.expired(row, time.time()):
            continue
        label = "负责人" if owner["lead"] else topic_label(Path(state_dir), row["topic_id"])
        lines.append(f"原题编号 token={row['token']} · 「{owner['project_name']}」{label}")
        lines.extend(question_lines(row))
        if pid not in seen:
            seen.add(pid)
            source = projects.read_record(state_dir, pid)
            refs = []
            for entry in project_memory.live(state_dir, source, style=False):
                facts = memory.describe(entry)
                if (facts["level"] == turn_source.LEVEL_OWNER and facts["valid"] == "active"
                        and facts["applies"] != project_memory.ONCE):
                    refs.append(f"〔project:{pid}:{entry['id']}〕{cut(entry['text'], 160)}")
            lines.extend([*refs[-8:], *owner_words(state_dir, source)])
    return "交给你审阅的原题（只用同一专项仍适用的主人依据，不确定就转问）：\n" + "\n".join(lines) if lines else ""


def pack_block(state_dir, project) -> str:
    """The lead's 状态 block of the questions held for it: empty when there are none (and without the switch)."""
    if not triage.enabled():
        return ""
    pid = str(project.get("id") or "")
    rows = [item for item in held_questions(state_dir, set(project.get("threads") or ()))
            if not pid or triage.of(item[1]).get("project") == pid]
    if not rows:
        return ""
    now, out = time.time(), []
    for _, row in rows:
        left = max(0, int(float(triage.of(row).get("deadline") or 0) - now))
        tid = str(row.get("topic_id") or "")
        bounces = consecutive_bounces(state_dir, project, tid)
        bounce_hint = (f"；已达打回上限 {bounces}/{triage.BOUNCE_MAX} 次，请代答或转主人" if bounces >= triage.BOUNCE_MAX
                       else f"；已连续打回 {bounces}/{triage.BOUNCE_MAX} 次" if bounces > 0 else "")
        out.append(f"- {topic_label(Path(state_dir), tid) or tid[:8]}（还剩 {left} 秒转给主人{bounce_hint}）\n"
                   + "\n".join("  " + line for line in question_lines(row)))
    return ("交给你的话题问题（有依据或低风险可逆实现细节用 project_answer；可自查自修或缺背景用 project_bounce 打回；红线或高代价用 project_escalate 转主人）：\n"
            + "\n".join(out))
