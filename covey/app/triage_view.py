"""The questions held for a project's lead, as the lead reads them (app/triage.py is the rest of the question triage; it imports this,
and app/project_lead.py puts ``pack_block`` in the lead's 专项状态)."""
from __future__ import annotations

import time
from pathlib import Path

from covey.core import board_read, memory, project_memory, projects, triage, turn_source
from covey.core.jobs import topic_job_records
from covey.core.text import cut
from covey.core.store import directory_store
from covey.core.topics import topic_label


def last_done_at(state_dir, topic_id) -> float:
    """Epoch timestamp of the latest cleanly finished (``done``) turn for ``topic_id``, or 0.0."""
    topic = str(topic_id or "")
    if not state_dir or not topic:
        return 0.0
    latest = 0.0
    for job in topic_job_records(Path(state_dir), topic):
        if job.get("status") == "done":
            at = float(board_read.ended_at(job) or 0.0)
            if at > latest:
                latest = at
    return latest


def consecutive_bounces(state_dir, project, topic_id) -> int:
    """Consecutive bounces for ``topic_id`` in ``project`` since its last reset event or cleanly finished (``done``)
    turn. Reads the persistent per-topic ``bounce_streaks`` counter first (independent of the rolling 40-row display
    list ``triage``); falls back to scanning ``triage`` only for legacy project records without an entry."""
    topic = str(topic_id or "")
    if not topic or not isinstance(project, dict):
        return 0
    done_at = last_done_at(state_dir, topic)
    streaks = project.get("bounce_streaks")
    if isinstance(streaks, dict) and topic in streaks:
        entry = streaks.get(topic)
        if not isinstance(entry, dict):
            return 0
        count = int(entry.get("count") or 0)
        at = float(entry.get("at") or 0.0)
        if count <= 0:
            return 0
        if done_at and at and at < done_at:
            return 0
        return count
    rows = project.get("triage") if isinstance(project.get("triage"), list) else []
    if not rows:
        return 0
    count = 0
    for row in reversed(rows):
        if not isinstance(row, dict) or str(row.get("topic") or "") != topic:
            continue
        if row.get("kind") != "bounced":
            break
        row_at = float(row.get("at") or 0.0)
        if done_at and row_at and row_at < done_at:
            break
        count += 1
    return count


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
