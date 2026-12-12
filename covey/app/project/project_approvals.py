"""Deploy approvals of a project (WAVE12 C4): the owner said yes to deploying a batch on a lead's question card, and the
lead hands the batch on with the approval's id, which the Bridge checks and writes at the head of the handoff.

- An approval is written by the Bridge only (``note``, from app/questions/questions.py once an answer is on its way): a question of the
  lead's ``project_ask`` whose ``kind`` is ``deploy`` and that carries a ``deploy`` object ({commits, topics, target}),
  answered by the owner himself (app/answers.py AnswerBy ``party`` owner: his click, his web answer, his words in the topic;
  never the butler's or a lead's), with what he picked saying yes (``granted``: an option's own ``grants_approval`` first,
  else app/questions/question_dedup.py ``polarity`` of its label; one pick that says no, or none that says yes, grants nothing).
  It goes into the project's record, field ``approvals`` (the last KEPT), as ``{id, kind, token, item, answer, commits,
  topics, target, asked_at, approved_at, by, expires_at, revoked_at, state, used_by}``, ``state`` ``active`` for TTL seconds.
- A no to a later deploy question of the same batch (a commit in common) revokes it (``revoked_at``, ``state`` revoked).
- ``check``: an approval the lead names is good only while ``active`` (``state_of``: revoked, consumed and expired are not), of
  this project (another project's id is not in this record), for the topic it names (when it names any), and only when every
  commit the task names is one of its batch. ``used`` consumes it (``used_by`` {topic, job, request, at}, ``state`` consumed): one
  approval, one hand-on. ``line`` is the Bridge's head line the topic reads; ``spoke_since`` the reminder that the owner said
  something after he said yes (a reminder, not a refusal).

The record is written under its own lock (core/projects.py update); nothing here sends anything."""
from __future__ import annotations

import re
import time
from pathlib import Path

from covey.core import ask_kinds, channel_ids, projects, turn_source
from covey.core.state import read_object
from covey.core.text import cut, stamp
from covey.core.topics import topic_file

FIELD = "approvals"
KEPT = 20
TTL = 72 * 3600  # WAVE12 §6.1 #10: a deploy approval stands three days, then the lead asks again.
ACTION_TTL = 24 * 3600  # Non-deploy high-risk approvals (delete/spend/send/occupy) stand 24 hours, single use.
ACTIVE, CONSUMED, EXPIRED, REVOKED = "active", "consumed", "expired", "revoked"
DEPLOY = "deploy"
KIND_LABELS = {kind.key: kind.short for kind in ask_kinds.KINDS}
SEQ = "approval_seq"  # The record's counter of approval ids (A1, A2…): an id is never given twice in a project.
COMMIT = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])")  # A commit id as a task names it (7 to 40 hex digits).
_TOPIC_SHORT_RE = re.compile(r"[Tt](\d+)")
_TOPIC_NUM_RE = re.compile(r"\d{1,10}")
_TOPIC_ID_RE = re.compile(r"[0-9a-fA-F]{16,128}")
TEXT = 200
_ROW_DEFAULTS = {"id": "", "kind": "", "target": "", "topics": None, "commits": None, "used_by": None,
                 "approved_at": 0, "expires_at": 0, "revoked_at": 0, "state": ""}


def _clean_text(value) -> str:
    return cut(" ".join(str(value or "").split()), TEXT)


def _strings(value, limit=40) -> list:
    return [_clean_text(item) for item in value if isinstance(item, str) and item.strip()][:limit] \
        if isinstance(value, list) else []


def deploy_question(question) -> bool:
    """Whether ``question`` asks to deploy a batch: kind deploy, explicit options, and non-empty commits and target."""
    if not isinstance(question, dict):
        return False
    plan = question.get("deploy")
    options = question.get("options")
    if question.get("kind") != DEPLOY or not isinstance(plan, dict) or not (isinstance(options, list) and options):
        return False
    return bool(_strings(plan.get("commits"))) and bool(_clean_text(plan.get("target")))


def approval_question(question) -> bool:
    """Whether ``question`` can issue a single-use approval token: deploy with non-empty commits/target, or any other
    high-risk kind (``ask_kinds.HIGH_RISK``) with explicit selectable options."""
    if not isinstance(question, dict):
        return False
    kind = question.get("kind")
    if kind == DEPLOY:
        return deploy_question(question)
    return kind in ask_kinds.HIGH_RISK and isinstance(question.get("options"), list) and bool(question["options"])


def granted(question, answer):
    """True when the owner's pick(s) ``answer`` (a record's ``answers[<id>]``: {"answers": [labels…]}) on ``question`` say yes
    to deploying, False when one says no, None when they say neither (free words, nothing picked). An option's own
    ``grants_approval`` (a bool) decides it; without one, app/questions/question_dedup.py ``polarity`` of its label."""
    from covey.app.questions.question_dedup import polarity

    picked = answer.get("answers") if isinstance(answer, dict) else None
    picked = [item for item in picked if isinstance(item, str) and item.strip()] if isinstance(picked, list) else []
    options = {str(option.get("label") or "").strip(): option for option in question.get("options") or ()
               if isinstance(option, dict)}
    said = []
    for label in picked:
        option = options.get(label.strip())
        if option is None:
            said.append(None)  # Free words, not an option: never an approval.
        elif isinstance(option.get("grants_approval"), bool):
            said.append(option["grants_approval"])
        else:
            said.append({"yes": True, "no": False}.get(polarity(label)))
    if False in said:
        return False
    return True if said and all(value is True for value in said) else None


def state_of(row, now=None) -> str:
    """What an approval row is now: revoked (``revoked_at``), consumed, expired (past ``expires_at``), else active."""
    now = time.time() if now is None else now
    if not isinstance(row, dict):
        return EXPIRED
    if (row.get("revoked_at") or 0) > 0 or row.get("state") == REVOKED:
        return REVOKED
    if row.get("state") == CONSUMED:
        return CONSUMED
    if now >= float(row.get("expires_at") or 0):
        return EXPIRED
    return ACTIVE


def rows(record) -> list:
    """The approval rows of a project's record, oldest first."""
    found = record.get(FIELD) if isinstance(record, dict) else None
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def find(record, approval_id) -> dict | None:
    wanted = str(approval_id or "").strip().upper()
    return next((row for row in rows(record) if str(row.get("id") or "").upper() == wanted), None) if wanted else None


def _same_commit(a, b) -> bool:
    a, b = a.lower(), b.lower()
    return a.startswith(b) or b.startswith(a)


def _shares(row, commits) -> bool:
    return any(_same_commit(mine, theirs) for mine in _strings(row.get("commits")) for theirs in commits)


def project_of(state_dir, topic_id):
    """(project id, record) when ``topic_id`` is a project's lead topic; None else."""
    found = projects.topic_project(state_dir, str(topic_id or ""))
    if found is None:
        return None
    record = projects.read_record(state_dir, found.id)
    if not record or str(record.get("lead_topic_id") or "") != str(topic_id or ""):
        return None
    return found.id, record


def note(state_dir, question, by, *, now=None, log=None, owner_action_token="", text_router=None) -> dict:
    """What the owner's answer of the question record ``question`` (status submitting, its ``answers`` saved) does to the
    project's approvals, written under the record's lock: ``{"granted": [ids], "revoked": [ids]}`` (both empty for anything but
    the owner's own answer of a lead's deploy question). ``by``: who answered (app/answers.py AnswerBy).

    For external plain-text channels (``channel="message"``), granting a high-risk approval additionally requires a valid
    single-use in-memory ``oa_`` token minted from a real owner inbound message and consumed via ``text_router`` so
    model prose or replayed text can never self-approve. Never raises."""
    done = {"granted": [], "revoked": []}
    try:
        from covey.app.answers import MESSAGE, answer_by

        who = answer_by(by)
        asked = [q for q in question.get("questions") or () if approval_question(q)]
        if not asked or question.get("origin") != "project_ask" or who is None or who.party != turn_source.PARTY_OWNER:
            return done
        if question.get("response_kind") == "feedback":
            return done
        found = project_of(state_dir, question.get("topic_id"))
        if found is None:
            return done
        now = time.time() if now is None else now
        answers = question.get("answers") if isinstance(question.get("answers"), dict) else {}
        decided = [(q, granted(q, answers.get(q.get("id")))) for q in asked]

        msg_ch = channel_ids.parse_channel(who.message_id)
        actor_ch = channel_ids.parse_channel(who.open_id)
        ext_ch = msg_ch if msg_ch not in ("", channel_ids.FEISHU, channel_ids.WEB) else (
            actor_ch if actor_ch not in ("", channel_ids.FEISHU, channel_ids.WEB) else ""
        )
        grant_allowed = True
        if who.channel == MESSAGE and any(yes is True for _, yes in decided) and (ext_ch or owner_action_token):
            token_channel = ext_ch or channel_ids.FEISHU
            grant_allowed = bool(
                text_router is not None
                and owner_action_token
                and text_router.consume_owner_token(
                    owner_action_token,
                    channel=token_channel,
                    actor_id=who.open_id,
                    message_id=who.message_id,
                )
            )
            if not grant_allowed and log is not None:
                log(f"high-risk plain-text approval denied without valid oa_ token channel={token_channel}")

        def change(record):
            kept = record[FIELD] = rows(record)
            for q, yes in decided:
                kind = str(q.get("kind") or DEPLOY)
                plan = q["deploy"] if kind == DEPLOY else (q.get("approval") if isinstance(q.get("approval"), dict) else {})
                commits = _strings(plan.get("commits")) if kind == DEPLOY else []
                raw_target = plan.get("target")
                if not raw_target and kind != DEPLOY:
                    raw_target = q.get("header") if q.get("header") else q.get("question")
                target = _clean_text(raw_target)
                if yes is False:
                    for row in kept:
                        if state_of(row, now) != ACTIVE:
                            continue
                        row_kind = str(row.get("kind") or DEPLOY)
                        if kind == DEPLOY and row_kind == DEPLOY and commits and _shares(row, commits):
                            row.update(revoked_at=now, state=REVOKED)
                            done["revoked"].append(row["id"])
                        elif kind != DEPLOY and row_kind == kind and (
                                (target and row.get("target") == target) or row.get("item") == str(q.get("id") or "")):
                            row.update(revoked_at=now, state=REVOKED)
                            done["revoked"].append(row["id"])
                    continue
                if yes is not True or not grant_allowed:
                    continue
                seq = int(record.get(SEQ) or 0) + 1
                record[SEQ] = seq
                pick = (answers.get(q.get("id")) or {}).get("answers") or []
                ttl = TTL if kind == DEPLOY else ACTION_TTL
                by_meta = {"party": who.party, "channel": who.channel, "message_id": who.message_id}
                if ext_ch:
                    by_meta["via_channel"] = ext_ch
                row = {"id": f"A{seq}", "kind": kind, "token": str(question.get("token") or ""), "item": str(q.get("id") or ""),
                       "answer": _clean_text("、".join(str(item) for item in pick if isinstance(item, str))),
                       "commits": commits, "topics": _strings(plan.get("topics")),
                       "target": target,
                       "asked_at": float(question.get("created_at") or 0), "approved_at": now,
                       "by": by_meta,
                       "expires_at": now + ttl, "revoked_at": 0, "state": ACTIVE, "used_by": []}
                kept.append(row)
                done["granted"].append(row["id"])
            del kept[:-KEPT]
        projects.update(state_dir, found[0], change)
    except Exception as exc:  # noqa: BLE001 - the answer goes on; without the approval the lead asks again
        if log is not None:
            log(f"deploy approval not noted token={question.get('token')}: {type(exc).__name__}")
        return {"granted": [], "revoked": []}
    return done


def named_commits(*texts) -> list:
    """The commit ids the texts name (COMMIT), once each, in order."""
    found = []
    for text in texts:
        for match in COMMIT.finditer(str(text or "")):
            if match.group(0) not in found:
                found.append(match.group(0))
    return found


def _topic_token(value) -> str:
    """Normalize a topic ref: short topic number -> canonical T<N>; hex topic_id -> lowercase; others stripped."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    match = _TOPIC_SHORT_RE.fullmatch(raw) or _TOPIC_NUM_RE.fullmatch(raw)
    if match:
        number = int(match.group(1) if match.lastindex else raw)
        return f"T{number}" if number > 0 else raw.lower()
    if _TOPIC_ID_RE.fullmatch(raw):
        return raw.lower()
    return raw


def _topic_keys(value, state_dir=None) -> set[str]:
    """Canonical matching keys for ``value``: its normalized form plus its T-number when ``value`` is a topic_id."""
    raw = str(value or "").strip()
    token = _topic_token(raw)
    if not token:
        return set()
    keys = {token}
    if state_dir and _TOPIC_ID_RE.fullmatch(raw):
        number = read_object(topic_file(Path(state_dir), raw.lower())).get("topic_number")
        if type(number) is int and number > 0:
            keys.add(f"T{number}")
    return keys


def _topic_allowed(topics, topic, state_dir=None) -> bool:
    """Whether ``topic`` (a 64-hex topic_id or short label) matches any entry in ``topics``."""
    target_keys = _topic_keys(topic, state_dir=state_dir)
    if not target_keys:
        return False
    allowed_keys = set()
    for item in topics:
        allowed_keys.update(_topic_keys(item, state_dir=state_dir))
    return bool(target_keys & allowed_keys)


def replayed(row, request, topic, state_dir=None) -> bool:
    """Whether ``row`` was consumed by the tool request ``request`` itself (for ``topic``, when given): the same call again
    (app/butler_requests.py answers a request once; a replay comes back with its id), not another hand-on."""
    if not request:
        return False
    target_keys = _topic_keys(topic, state_dir=state_dir) if topic else set()
    return any(isinstance(item, dict) and item.get("request") == request
               and (not target_keys or bool(target_keys & _topic_keys(item.get("topic"), state_dir=state_dir)))
               for item in row.get("used_by") or ())


def check(record, approval_id, commits, *, topic="", request="", now=None, state_dir=None) -> tuple:
    """(the approval row, '') when ``approval_id`` is good for handing on an approved high-risk action (with deploy
    commit batch check) to ``topic``; (None, why) else: not of this project, revoked, consumed (but by the request
    ``request`` itself: ``replayed``), expired, for other topics (or topic-restricted on a new topic start), or a commit
    the task names is not in a deploy batch."""
    now = time.time() if now is None else now
    row = find(record, approval_id)
    if row is None:
        return None, f"没有授权凭证 {approval_id}：只有这个专项里用户在问题卡上同意后 Bridge 给的凭证才算（别的专项的不算）。"
    view = {**_ROW_DEFAULTS, **row}
    kind = str(view["kind"] or DEPLOY)
    label = KIND_LABELS.get(kind, "高风险操作")
    ttl_hours = (TTL if kind == DEPLOY else ACTION_TTL) // 3600
    state = state_of(row, now)
    if state == CONSUMED and replayed(row, request, topic, state_dir=state_dir):
        state = ACTIVE
    if state == REVOKED:
        return None, f"授权凭证 {row['id']} 已撤销：用户后来对这项{label}说了不同意。要继续就用 project_ask 重新问用户。"
    if state == CONSUMED:
        return None, f"授权凭证 {row['id']} 已经用过（一次授权只派一次{label}）。要再做就用 project_ask 重新问用户。"
    if state == EXPIRED:
        return None, f"授权凭证 {row['id']} 已过期（{ttl_hours} 小时内有效）。要{label}就用 project_ask 重新问用户。"
    topics = _strings(view["topics"])
    if topics:
        if not str(topic or "").strip():
            return None, f"授权凭证 {row['id']} 限定只能给 {'、'.join(topics)} 执行{label}，不能用来新开话题。"
        if not _topic_allowed(topics, topic, state_dir=state_dir):
            return None, f"授权凭证 {row['id']} 只给 {'、'.join(topics)} 执行{label}，不包括这个话题。"
    if kind == DEPLOY:
        batch = _strings(view["commits"])
        if not batch:
            return None, f"授权凭证 {row['id']} 没列提交列表，不能用于部署，请用 project_ask 重新问用户。"
        outside = [commit for commit in commits if not any(_same_commit(commit, mine) for mine in batch)]
        if outside:
            return None, (f"任务说明里的提交 {'、'.join(outside)} 不在授权凭证 {row['id']} 的这一批里（{'、'.join(batch)}）："
                          "只派用户同意的那几个，或用 project_ask 重新问用户。")
    return row, ""


def claim(state_dir, project_id, approval_id, commits=(), *, topic="", job="", request="", now=None) -> tuple:
    """Atomically validate ``approval_id`` and consume it under the project record's lock before dispatch.
    Returns ``(row_copy, '')`` when claimed (or replayed by the same ``request``), else ``(None, why)``."""
    now = time.time() if now is None else now
    outcome: list[tuple[dict | None, str]] = []

    def change(record):
        row, why = check(record, approval_id, commits, topic=topic, request=request, now=now, state_dir=state_dir)
        if row is None:
            outcome.append((None, why))
            return
        if not (state_of(row, now) == CONSUMED and replayed(row, request, topic, state_dir=state_dir)):
            row["used_by"] = [*(item for item in row.get("used_by") or () if isinstance(item, dict)),
                              {"topic": str(topic or ""), "job": str(job or ""), "request": str(request or ""), "at": now}]
            row["state"] = CONSUMED
        outcome.append((dict(row), ""))

    projects.update(state_dir, project_id, change)
    if not outcome:
        return None, "没有找到这个专项的记录，无法核验授权凭证。"
    return outcome[0]


def bind_topic(state_dir, project_id, approval_id, topic, request="") -> None:
    """Record the newly created ``topic`` on the consumed ``used_by`` entry for ``approval_id`` after ``topic_start``."""
    if not topic:
        return

    def change(record):
        row = find(record, approval_id)
        if row is None:
            return
        entries = [item for item in (row["used_by"] if "used_by" in row else ()) if isinstance(item, dict)]
        empty = [item for item in reversed(entries) if not item.get("topic")]
        chosen = next((item for item in empty if request and item.get("request") == request), empty[0] if empty else None)
        if chosen is not None:
            chosen["topic"] = str(topic)

    projects.update(state_dir, project_id, change)


def release(state_dir, project_id, approval_id, request="") -> bool:
    """Roll back an unfulfilled ``claim`` when dispatch failed before creating a topic or queuing work, restoring
    ``state`` to active if no other consumption remains and the approval was not revoked."""
    if not approval_id:
        return False
    released = []

    def change(record):
        row = find(record, approval_id)
        if row is None or row.get("state") != CONSUMED:
            return
        entries = [item for item in (row["used_by"] if "used_by" in row else ()) if isinstance(item, dict)]
        if request:
            kept = [item for item in entries if item.get("request") != request]
        else:
            kept = entries[:-1]
        if len(kept) == len(entries):
            return
        row["used_by"] = kept
        if not kept and not (row.get("revoked_at") or 0):
            row["state"] = ACTIVE
        released.append(row["id"])

    projects.update(state_dir, project_id, change)
    return bool(released)


def line(row) -> str:
    """The Bridge's head line of a handoff with approval ``row``: who said yes, when, exact action/target scope, and id."""
    view = {**_ROW_DEFAULTS, **row}
    kind = str(view["kind"] or DEPLOY)
    target = str(view["target"] or "").strip() or "（问题卡上没写目标）"
    approved_at = stamp(view["approved_at"], "%m-%d %H:%M", "")
    if kind == DEPLOY:
        commits = "、".join(_strings(view["commits"])) or "（问题卡上没列提交）"
        return (f"用户 {approved_at} 在问题卡上同意部署这一批：提交 {commits}；目标 {target}"
                f"（凭证 {view['id']}，仅限此操作与目标，超出须另问用户）。")
    label = KIND_LABELS.get(kind, "高风险操作")
    return (f"用户 {approved_at} 在问题卡上同意{label}：目标 {target}"
            f"（凭证 {view['id']}，仅此一次，仅限此操作与目标，超出须另问用户）。")


def spoke_since(record, row) -> bool:
    """Whether the owner said something in the project after he said yes to ``row`` (``owner_at``, app/project/project_loop.py)."""
    return float(record.get("owner_at") or 0) > float(row.get("approved_at") or 0) + 1


def used(state_dir, project_id, approval_id, *, topic, job, request="", now=None) -> bool:
    """Consume ``approval_id``: ``used_by`` gets {topic, job, request, at} (``job`` the lead's turn, ``request`` its tool call)
    and ``state`` consumed, under the record's lock; False when it was no longer active by then (another hand-on took it)."""
    now = time.time() if now is None else now
    taken = []

    def change(record):
        row = find(record, approval_id)
        if row is None or state_of(row, now) != ACTIVE:
            return
        row["used_by"] = [*(item for item in row.get("used_by") or () if isinstance(item, dict)),
                          {"topic": str(topic or ""), "job": str(job or ""), "request": str(request or ""), "at": now}]
        row["state"] = CONSUMED
        taken.append(row["id"])
    projects.update(state_dir, project_id, change)
    return bool(taken)


def revoke(state_dir, project_id, approval_id, *, now=None) -> bool:
    """Revoke ``approval_id`` (``revoked_at``, ``state`` revoked) while it is active; whether it was."""
    now = time.time() if now is None else now
    taken = []

    def change(record):
        row = find(record, approval_id)
        if row is not None and state_of(row, now) == ACTIVE:
            row.update(revoked_at=now, state=REVOKED)
            taken.append(row["id"])
    projects.update(state_dir, project_id, change)
    return bool(taken)


def answer_line(state_dir, question) -> str:
    """What the lead's continuation reads of the approvals its owner's answer to ``question`` gave or took: '' for none."""
    found = project_of(state_dir, question.get("topic_id")) if isinstance(question, dict) else None
    if found is None:
        return ""
    token = str(question.get("token") or "")
    made = [row for row in rows(found[1]) if row.get("token") == token and state_of(row) == ACTIVE]
    lines = []
    for row in made:
        kind = str(row.get("kind") or DEPLOY)
        if kind == DEPLOY:
            lines.append(
                f"[Bridge] 用户在问题卡上同意部署（凭证 {row['id']}，{TTL // 3600} 小时内有效、只能用一次）：派部署时 "
                f"project_topic_send 或 project_topic_start 带 approval=\"{row['id']}\"，任务说明只写这一批的提交"
                f"（{'、'.join(_strings(row.get('commits'))) or '问题卡上没列提交'}）。"
            )
        else:
            label = KIND_LABELS.get(kind, "高风险操作")
            lines.append(
                f"[Bridge] 用户在问题卡上同意{label}（凭证 {row['id']}，{ACTION_TTL // 3600} 小时内有效、只能用一次）："
                f"派活时 project_topic_send 或 project_topic_start 带 approval=\"{row['id']}\""
                f"（目标：{row.get('target') or '问题卡上写明的对象'}）。"
            )
    return "\n".join(lines)


def active_lines(record, now=None) -> list:
    """The pack's lines of the approvals still good: id, kind, commits/target, until when."""
    now = time.time() if now is None else now
    out = []
    for row in rows(record):
        if state_of(row, now) != ACTIVE:
            continue
        kind = str(row.get("kind") or DEPLOY)
        until = stamp(row.get("expires_at"), "%m-%d %H:%M", "")
        if kind == DEPLOY:
            out.append(f"- 部署授权 {row['id']}：提交 {'、'.join(_strings(row.get('commits'))) or '（没列）'}；目标 "
                       f"{row.get('target') or '（没写）'}；{until} 前有效，派部署时带 approval")
        else:
            label = KIND_LABELS.get(kind, "高风险操作")
            out.append(f"- {label}授权 {row['id']}：目标 {row.get('target') or '（没写）'}；{until} 前有效，派活时带 approval")
    return out
