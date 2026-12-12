"""A topic's first run after 🔁 换配置 rebinds it (app/launch/harness_switch.py, app/binding.py).

The next message after a rebind starts a fresh native session on the new Harness. Its first
prompt carries, instead of the whole conversation, the path of a transcript file written for it: every user
message and final reply of the topic, plus where each earlier Harness keeps its native
session. Any Harness can read a file, while a deep link (such as Codex's) only
opens in its own client. When the old binding has a session its backend can summarize (``handoff_summary``, which it
declares in ``provides``, core/gates.py HANDOFF_SUMMARY: Claude Code's on a fork of the session, backends/claude/handoff.py;
Codex's on an ephemeral fork of its thread, backends/codex/handoff.py), the old model's short summary comes with it
(<topic>/handoff/summary-r<revision>.md) and only the last round in plain text; otherwise (no session, another
Harness, a switch recorded before the summary existed or with a ↩️ 回退 pending, a failure or timeout) the last
HANDOFF_ROUNDS rounds. While the summary is asked for, a Bridge line on the task card says so, then its outcome.
No summary either of a session the Bridge has blocked or whose last turn a safety refusal stopped or retried
(``refused_session``): a fork would send the refused conversation again, to the model that refused it. Nor of one the
old model very likely cannot answer now (``unfit``), told without asking it (this runs in the task runner, which has no
availability watch of its own): the session's last turn failed on its login, quota, model, connection or a policy block
(``stopped_session``, STOPPED_BY); the background calls found the old Harness broken (core/assist.py, the 辅助模型's
record) or its model's last task failed that way within NOT_NOW_SECONDS (app/availability.py's backend-health); its
gateway's quota is held (core/quota_hold.py); or its backend refuses such a turn before it starts (``start_refusal``:
Antigravity's held quota, a model gone from its list). The backends wait at most their own handshake limit for the old
model's first sign (backends/claude/handoff.py, backends/codex/handoff.py FIRST_SECONDS) before they give up.
The handoff is the new binding's alone until one of its runs has finished with a session the topic may resume
(``settled``); a later fresh session of the same binding (a safety-refusal retry, a pointer cleared after a
failed turn, a ↩️ 回退 of a session's first turn) starts from its own history like any other fresh turn.
Each message in plain text is cut at MESSAGE_CHARS (no whole history for the new model
to cache again). SwitchHandoff is one Harness's side of it, with the 🔁 换配置 control on its
ended task cards (and ↩️ 回退 beside it on a finished one, app/launch/rewind.py).
"""
from __future__ import annotations

import dataclasses
import json
import re
import time
from pathlib import Path

from covey.app import availability
from covey.app.binding import latest_switch_revision
from covey.cards.switch_form import handoff_block
from covey.cards.topic_actions import switch_panel, topic_panel
from covey.core import gates
from covey.core import assist, devices, quota_hold, worker_failover
from covey.core.defaults import work_mode_tag
from covey.core.harness import backend_capabilities, provides
from covey.core.jobs import find_job_record, topic_turns
from covey.core.session_guard import session_is_blocked
from covey.core.state import epoch_seconds, write_private_text
from covey.core.history_storage import history_lines, maybe_save_full_text, recent_rounds, save_full_text
from covey.core.topics import proxy_topic, read_topic, topic_traits

HANDOFF_ROUNDS = 3  # Rounds the new Harness gets in plain text without a summary; the rest stays in the transcript file.
SUMMARY_ROUNDS = 1  # With a summary.
MESSAGE_CHARS = 2000  # Of each message in plain text.
RECENT_HISTORY_BUDGET_BYTES = 16 * 1024  # Total UTF-8 bytes of "最近的对话" so old turns cannot crowd out the latest message.
CUT = "…（完整内容见记录文件）"
_TRANSCRIPT_PATH_RE = re.compile(r"^- 完整会话记录：([^\n（]+)", re.M)
SUMMARY_CHARS = 4000  # Of the summary in the prompt; the file keeps it whole.
WAITING = "正在请原模型写交接摘要（最多 3 分钟），写好后再开始本轮。"
STOPPED = "已停止，没有写交接摘要。"
# Card lines of a summary not asked for: the old session may not run again, or its model very likely cannot answer now.
# Keyed by refused_session's, stopped_session's (``last turn <code>``) and unfit's reason, each line says why.
_RAW = f"不再续接它写交接摘要，改为把最近 {HANDOFF_ROUNDS} 轮原文交给新模型。"
REFUSED = {"policy refusal": "原会话被安全拒绝停过，" + _RAW,
           "policy fallback": "原会话因官方模型降级停过，" + _RAW,
           "policy retry": "原会话是安全拒绝后换旧模型的重试，" + _RAW,
           "session blocked": f"原会话已禁止续接，没有写交接摘要，改为把最近 {HANDOFF_ROUNDS} 轮原文交给新模型。"}
# Why no summary was written, as the 交接 block on the first task card says it (cards/switch_form.py handoff_block), by
# the reason the log line names; a backend's own outcome (超过 180 秒, 出错（…）, 回答为空) is said as it is.
WHY_WORDS = {"no session": "原来的配置还没有会话", "not supported": "原来的 Harness 不会写交接摘要",
             "policy refusal": "原会话被安全拒绝停过", "policy fallback": "原会话因官方模型降级停过",
             "policy retry": "原会话是安全拒绝后的重试", "session blocked": "原会话已禁止续接",
             "rewind pending": "更换时还有一步回退没做完",
             "device": "原会话在设备上", "workdir missing": "原来的工作目录不在了",
             "assist broken": "原来的 Harness 刚在后台调用里失败过（登录、额度或连接）",
             "model failing": "原来的模型最近一次任务失败了，现在多半还用不了",
             "quota held": "原来的模型所在网关额度用完了", "start refused": "原来的模型现在开不了新的一轮"}
# The ends of the old session's last turn after which its model very likely cannot write a summary now (``stopped_session``):
# the code its job record says, in the words of the 交接 block and the card line.
STOPPED_BY = {"authentication_error": "登录失效", "quota_exhausted": "额度用完", "model_unavailable": "所选模型用不了",
              "model_blocked": "账号被暂停使用这个模型", "policy_refusal": "官方安全拒绝", "transport_error": "连不上模型服务",
              "request_hung": "模型请求一直没有回应", "runaway_loop": "触发防死循环保护",
              "server_fault": "模型服务故障", "rate_limited": "模型服务限流",
              "process_exit": "进程异常退出", "root_failed": "模型返回了错误"}
WHY_WORDS.update({f"last turn {code}": f"原会话上一轮因{words}停下" for code, words in STOPPED_BY.items()})
REFUSED.update({why: f"{WHY_WORDS[why]}，不再请原模型写交接摘要，改为把最近 {HANDOFF_ROUNDS} 轮原文交给新模型。"
                for why in ("assist broken", "model failing", "quota held", "start refused")})
REFUSED.update({f"last turn {code}": f"原会话上一轮因{words}停下，不再请原模型写交接摘要，改为把最近 {HANDOFF_ROUNDS} 轮原文交给新模型。"
                for code, words in STOPPED_BY.items()})
# A Harness's last task failed this way on the old model within availability.NOT_NOW_SECONDS: the summary would too.
FAILING = availability.NOT_NOW | {"model_unavailable", "transport_error"}
# A break of the background calls that is the old model's only when it names that model (another model may answer).
MODEL_BREAKS = frozenset({"model_unavailable", "model_blocked"})
SUMMARY_PROMPT = (
    "[Bridge 交接请求] 本话题即将换到另一个模型接着做，它看不到这段会话。请直接回复一份简短交接摘要，不调工具、不继续干活。"
    "用本话题的语言写，1000 字以内，只写会话里确有的事实：当前目标、已定结论、做到哪一步、涉及文件和提交、未决问题和下一步。"
)


def tagged(mode):
    """" · Adaptive" after a binding's model and budget; nothing for the default mode."""
    tag = work_mode_tag(mode)
    return " · " + tag if tag else ""


def _binding_label(binding):
    effort = binding.get("effort") or "模型默认"
    return (f"{binding.get('title') or binding.get('harness_id')} · {binding.get('model') or '默认模型'}（{effort}）"
            + tagged(binding.get("work_mode")))


def transcript_path_of(handoff: str) -> Path | None:
    """Extract the transcript file path written by ``handoff_note`` / ``relay_note``, or None."""
    match = _TRANSCRIPT_PATH_RE.search(str(handoff or ""))
    return Path(match.group(1).strip()) if match else None


def _full_text_path(ctx, row: dict) -> str:
    """Locate or lazily materialize the full-text file path for a history row whose saved content is a shortened view."""
    recorded = str(row.get("full_text_path") or "").strip()
    if recorded and Path(recorded).is_file():
        return recorded
    if ctx is None or row.get("role") != "user":
        return ""
    mid = str(row.get("message_id") or "").strip()
    state_dir = getattr(ctx, "state_dir", None)
    history_path = getattr(ctx, "history_path", None)
    if not mid or not state_dir or not history_path:
        return ""
    content = str(row.get("content") or "")
    # Only probe job records for rows that look summarized or handed off, avoiding disk scans on plain messages.
    if not (mid.startswith("main-") or content.rstrip().endswith("…") or content.startswith(("↪ ", "[合并转发"))):
        return ""
    job = find_job_record(Path(state_dir), mid)
    if not isinstance(job, dict):
        return ""
    return maybe_save_full_text(Path(history_path), mid, content, str(job.get("prompt_text") or ""))


def write_transcript(ctx, topic):
    """The topic's whole conversation as one Markdown file; returns (path, rounds)."""
    switches = topic.get("switches") or []
    lines = [f"# 话题完整会话记录（话题 {topic.get('topic_number') or topic.get('topic_id', '')[:12]}）", "",
             f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S %Z')}；工作区：{topic.get('workspace_name')}（{topic.get('workdir')}）",
             "按时间顺序记录本话题每条用户消息和每轮最终回复，不含工具调用过程。", ""]
    if switches:
        lines.append("配置更换记录：")
        lines += [f"- {time.strftime('%m-%d %H:%M', time.localtime(s['at']))} "
                  f"{_binding_label(s['from'])} → {_binding_label(s['to'])}"
                  + (f"；工作目录 {s['from']['workdir']} → {s['to']['workdir']}" if moved(s) else "") for s in switches]
        lines += ["", "之前各模型的原生会话记录（含工具调用细节，格式由各 Harness 自定）："]
        lines += [f"- {_binding_label(s['from'])}：" + (s["from"].get("transcript") or
                  (f"会话 {s['from']['session_id']}，文件未找到" if s["from"].get("session_id") else "没有原生会话"))
                  for s in switches]
        lines.append("")
    # History times have whole seconds; a switch needs an idle topic, so its second starts the new binding.
    bindings = [(int(s["at"]), s["to"]) for s in switches]
    current = switches[0]["from"] if switches else {"title": "", "model": topic.get("model"), "effort": topic.get("effort")}
    rounds, answered = 0, True
    for raw in history_lines(ctx.history_path):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("role") not in {"user", "assistant"}:
            continue
        content = str(row.get("content") or "").strip()
        if not content:
            continue
        at = epoch_seconds(str(row.get("time")))
        while bindings and at is not None and bindings[0][0] <= at:
            current = bindings.pop(0)[1]
            lines += ["", f"---- 以下由 {_binding_label(current)} 接手 ----", ""]
        if row["role"] == "user":
            if answered:
                rounds += 1
                answered = False
            full_path = _full_text_path(ctx, row)
            body = f"{content}\n\n（完整原文见 {full_path}）" if full_path and full_path not in content else content
            lines += [f"## 第 {rounds} 轮 · 用户 · {row.get('time', '')}", "", body, ""]
        else:
            answered = True
            label = _binding_label(current) if current.get("title") else "回复"
            lines += [f"## 第 {rounds} 轮 · 回复（{label}） · {row.get('time', '')}", "", content, ""]
    path = ctx.history_path.parent / "handoff" / f"transcript-r{topic.get('binding_revision', 1)}.md"
    write_private_text(path, "\n".join(lines) + "\n")
    return path, rounds


def moved(switch):
    """The switch changed the topic's directory (another workspace or run mode)."""
    before, after = switch["from"].get("workdir"), switch["to"].get("workdir")
    return bool(before and after and before != after)


def _say(note, text):
    """``note(text)`` when given; a card line that fails does not stop the turn."""
    if note is None:
        return
    try:
        note(text)
    except Exception:  # noqa: BLE001 - only the card line failed
        pass


def _show(show, element):
    """``show(element)`` when given (the 交接 block on the task card); a card write that fails does not stop the turn."""
    if show is None:
        return
    try:
        show(element)
    except Exception:  # noqa: BLE001 - only the block failed
        pass


def capped(rows, limit=MESSAGE_CHARS, *, transcript_path=None, ctx=None, max_total_bytes=0):
    """``rows`` with each long message cut at ``limit`` characters and annotated with its full-text file path, plus
    any display-summarized row linked to its saved full text. When ``max_total_bytes`` > 0, keeps the newest rows within
    that UTF-8 byte budget so recent history cannot crowd out the turn's latest message."""
    tpath = str(transcript_path) if transcript_path else ""
    out = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        content = row.get("content")
        if not isinstance(content, str):
            out.append(row)
            continue
        full_path = _full_text_path(ctx, row) if ctx is not None else str(row.get("full_text_path") or "")
        if len(content) > limit:
            target = full_path or tpath
            if not target and ctx is not None and getattr(ctx, "history_path", None):
                target = save_full_text(Path(ctx.history_path), str(row.get("message_id") or ""), content)
            suffix = f"{CUT}：{target}" if target else CUT
            row = {**row, "content": content[:limit] + suffix}
        elif full_path and full_path not in content:
            row = {**row, "content": f"{content}\n（完整原文见 {full_path}）"}
        out.append(row)
    if max_total_bytes <= 0 or not out:
        return out
    kept = []
    used = 0
    for row in reversed(out):
        text = str(row.get("content") or "") if isinstance(row, dict) else str(row)
        cost = len(text.encode("utf-8")) + 16
        if kept and used + cost > max_total_bytes:
            break
        kept.append(row)
        used += cost
    kept.reverse()
    omitted = len(out) - len(kept)
    if omitted > 0:
        where = tpath or (str(ctx.history_path) if ctx is not None and getattr(ctx, "history_path", None) else "")
        hint = f"（完整记录见 {where}）" if where else ""
        kept.insert(0, {"role": "assistant", "content": f"（更早 {omitted} 条对话已按预算折叠{hint}）"})
    return kept


def settled(ctx, revision):
    """Whether a run of binding ``revision`` has finished with a session the topic may resume: its job record
    has the revision, a session and ``native_resume_allowed`` (written when the turn is delivered, the same
    condition under which app/turns/turn_settle.py records the session pointer). Found once, it is kept as
    <topic>/handoff/settled-r<revision>, so records removed later do not matter. Job records rather than the
    history: a failed or stopped turn writes a reply row too, and a first run stopped before it started would
    then lose the handoff it never used."""
    marker = ctx.history_path.parent / "handoff" / f"settled-r{revision}"
    if marker.exists():
        return True
    try:
        found = any(int(r.get("binding_revision") or 0) == revision and r.get("session_id")
                    and r.get("native_resume_allowed") is True for r in topic_turns(ctx.state_dir, ctx.topic_id))
    except (OSError, ValueError, TypeError):
        return False
    if found:
        try:
            write_private_text(marker, "")
        except OSError:
            pass
    return found


def refused_session(ctx, backend, session_id):
    """Why the old binding's ``session_id`` may not be forked for a summary, or '' (a key of REFUSED): when the
    latest job of that session was stopped by the policy guard, "policy refusal" or "policy fallback" after its
    event's kind (core/model_policy.py), else "policy retry" when it was the retry on an older model after a
    refusal (app/turns/policy_retry.py; in all three the fork would resend that conversation to the model that stopped
    or refused it), "session blocked" when the Bridge has blocked the native session (core/session_guard.py:
    never resumed automatically; an unreadable guard counts). The session's jobs are read from the archive too: a topic
    quiet a month has them all in jobs/archive/, and the refusal must not be lost with them."""
    try:
        latest = next((r for r in topic_turns(ctx.state_dir, ctx.topic_id) if r.get("session_id") == session_id), None)
    except (OSError, ValueError, TypeError):
        latest = None
    if latest is not None:
        stop = latest.get("policy_stop")
        if stop:
            return "policy fallback" if isinstance(stop, dict) and stop.get("kind") == "fallback" else "policy refusal"
        if latest.get("policy_retry"):
            return "policy retry"
    try:
        return "session blocked" if session_is_blocked(ctx, backend, session_id) else ""
    except ValueError:
        return "session blocked"


def stopped_session(ctx, session_id) -> str:
    """The failure code (a key of STOPPED_BY) the latest job of the old binding's ``session_id`` ended with, when it failed or
    timed out on one of them; '' otherwise (or when the records cannot be read). Read from the job records, not the
    Bridge's memory: this runs in the task runner."""
    try:
        latest = next((r for r in topic_turns(ctx.state_dir, ctx.topic_id) if r.get("session_id") == session_id), None)
    except (OSError, ValueError, TypeError):
        return ""
    if latest is None:
        return ""
    code = latest.get("failure_code")
    return code if latest.get("status") in ("failed", "timed_out") and code in STOPPED_BY else ""


def unfit(state_dir, harness, model, now=None) -> str:
    """Why the old binding's Harness ``harness`` on ``model`` very likely cannot write a summary now, as the Bridge's
    records say (the module docstring), or '': "assist broken", "model failing", "quota held". Never raises."""
    now = time.time() if now is None else now
    try:
        for row in assist.breaks(assist.read(state_dir, fresh=True), harness, now):  # Each lane's, and the old Harness-wide one.
            if row.get("code") not in MODEL_BREAKS or not row.get("model") or row.get("model") == model:
                return "assist broken"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        rows = [r for r in availability.snapshot(state_dir) if r.get("backend") == harness
                and isinstance(r.get("checked_at"), (int, float))]
        mine = [r for r in rows if r.get("model") == (model or "")]
        latest = max(mine, key=lambda r: r["checked_at"], default=None)
        if (latest is not None and latest.get("status") == "failed" and latest.get("error") in FAILING
                and now - latest["checked_at"] < availability.NOT_NOW_SECONDS):
            return "model failing"
        # A lost login is the account's: whichever of its models said it last.
        latest = max(rows, key=lambda r: r["checked_at"], default=None)
        if (latest is not None and latest.get("status") == "failed" and latest.get("error") == "authentication_error"
                and now - latest["checked_at"] < availability.NOT_NOW_SECONDS):
            return "model failing"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    try:
        if model and quota_hold.blocks(state_dir, harness, model, now) is not None:
            return "quota held"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return ""


def start_refused(backend, target) -> str:
    """The old backend's own refusal of a turn on ``target`` (BackendRuntime.start_refusal: Antigravity's held quota, a model
    gone from its list), "start refused"; '' for none, and when asking it fails."""
    check = getattr(backend, "start_refusal", None)
    if not callable(check):
        return ""
    try:
        return "start refused" if check(target) else ""
    except Exception:  # noqa: BLE001 - a check that fails refuses nothing
        return ""


def failover_lines(switch) -> str:
    """What a move to the 备用池's backup model adds to the handoff (app/turns/worker_failover.py, app/binding.py
    switch_topic ``failover``): why the old model was left, and the write repositories to sort out before anything else
    (core/worker_failover.py check_line: whose their changes are is not known)."""
    moved = switch.get("failover") if isinstance(switch.get("failover"), dict) else None
    if moved is None:
        return ""
    why = worker_failover.REASONS.get(str(moved.get("reason") or ""), "受限")
    how = "Bridge 按用户预设的备用池自动切过来" if moved.get("auto") else "用户点了「用备用模型接着做」"
    trees = [tree for tree in moved.get("check") or () if isinstance(tree, dict) and isinstance(tree.get("changes"), int)]
    return (f"- 换模型的原因：原模型{why}，{how}；上一轮要做的事由你接着做完。\n"
            + (worker_failover.check_line(trees) if trees else ""))


def handoff_note(topic, path, rounds, summary="", summary_path=None):
    switch = topic["switches"][-1]
    place = (f"工作目录从 {switch['from']['workdir']} 换成了上面的当前工作目录；之前各轮的改动在原目录里，"
             "没有提交的不会出现在新目录，需要时去原目录看。\n" if moved(switch) else "工作区不变，仍是上面的当前工作目录。\n")
    kept = SUMMARY_ROUNDS if summary else HANDOFF_ROUNDS
    if len(summary) > SUMMARY_CHARS:
        summary = summary[:SUMMARY_CHARS] + "…（完整摘要见摘要文件）"
    where = f"，原文在 {summary_path}" if summary_path else ""
    brief = f"- 交接摘要（{_binding_label(switch['from'])} 在更换前写的{where}）：\n\n{summary}\n\n" if summary else ""
    return (f"\n\n本话题刚从 {_binding_label(switch['from'])} 更换为 {_binding_label(switch['to'])}，由你接着处理。"
            + place + failover_lines(switch) + brief +
            f"- 完整会话记录：{path}（共 {rounds} 轮，按时间顺序记录每条用户消息和每轮最终回复，不含工具调用过程）。"
            f"上面的“最近的对话”只有最近 {kept} 轮原文（每条最多 {MESSAGE_CHARS} 字）；"
            "需要更早的背景、决定或产物位置时先读这个文件，不要凭印象猜。文件较大时分段读取。\n"
            "- 记录开头列出了之前各模型的原生会话文件，需要工具调用细节时再查。\n"
            "- 更换前留下的待确认问题已作废，按用户最新的消息继续。")


RELAY_DIGEST = 6000  # Characters of the old conversation's own record a relay hands on (backend ``session_digest``).


def relay_note(why, path, rounds, digest="") -> str:
    """What a new conversation is told when the topic's old one could not go on (app/turns/sessions.py ``relay``: the
    account it began on is out, ``why``): the transcript file (``write_transcript``; ``path`` None: none could be
    written) and the old conversation's last steps from this machine's own record (``digest``, '' none)."""
    record = (f"- 完整会话记录：{path}（共 {rounds} 轮，按时间顺序记录每条用户消息和每轮最终回复，不含工具调用过程）。"
              "上面的“最近的对话”只有最近几轮；需要更早的背景、决定或产物位置时先读这个文件，不要凭印象猜。"
              "文件较大时分段读取。\n" if path else "")
    steps = (f"- 原会话最后做到哪（本机会话记录的摘录，含工具调用，可能不全）：\n\n{digest.strip()}\n\n"
             if str(digest or "").strip() else "")
    return (f"\n\n本话题原来的会话不能接着用了：{why}。会话不带到别的账号上续，这一轮是新会话，由你接着处理；"
            "工作区不变，仍是上面的当前工作目录。\n" + record + steps
            + "- 上一轮如果是中途停下的，先核对已经做过的步骤和改过的文件，做完的不要重做。")


def relay_handoff(ctx, backend, relay) -> str:
    """``relay_note`` of the topic's turn whose conversation ``relay["from"]`` did not go on (``relay["why"]``), the
    transcript written now and the backend's own record of the old conversation read (``session_digest``, when it
    has one); '' without a relay. Nothing is asked of any model."""
    old, why = str((relay or {}).get("from") or ""), str((relay or {}).get("why") or "")
    if not old or not why:
        return ""
    try:
        path, rounds = write_transcript(ctx, read_topic(ctx))
    except (OSError, ValueError, KeyError, TypeError):
        path, rounds = None, 0
    reader = backend.session_digest if provides(backend, ctx, gates.SESSION_DIGEST) else None
    try:
        digest = str(reader(ctx, old, RELAY_DIGEST) or "") if reader is not None else ""
    except Exception:  # noqa: BLE001 - the handoff goes without it
        digest = ""
    return relay_note(why, path, rounds, digest)


def can_rewind(harness, ctx) -> bool:
    """The panel has ↩️ 回退 (app/launch/rewind.py): the Harness can drop a turn; not in a 代答 topic, whose replies
    have gone to the contact."""
    return backend_capabilities(harness.backend, ctx).rewind and not proxy_topic(ctx) and topic_traits(ctx).rewind


def topic_controls(harness, ctx, job_id):
    """换配置 and 回退 under turn #job_id of ``ctx``'s topic run by ``harness`` (cards/topic_actions.py topic_panel):
    at the bottom of its task card (``attach_topic_controls``), or of its answer card when it has none (a quick
    answer, app/turns/answer_delivery.py); None when there are none."""
    if not ctx.topic_id:
        return None
    name = ctx.options.get("harness_id")
    return topic_panel(ctx.topic_id, job_id, (name, ctx.options.get("binding_revision", 1)) if name else None,
                       rewind=can_rewind(harness, ctx), switch=topic_traits(ctx).switch_config)


class SwitchHandoff:
    """One Harness's side of a 换配置 switch: the controls on an ended task card and the
    handoff into its first run after a switch.

    - ``harness``: the Harness a switched topic now runs on (and whether it can rewind).
    - ``runtime``: the log.
    - ``cards``: the controls on the task card.
    - ``topics``: the Bridge's Topics (its ``apps``), for the old binding's summary; None for an app built alone.
    """

    def __init__(self, harness, *, runtime, cards, topics=None) -> None:
        self.harness = harness
        self.runtime = runtime
        self.cards = cards
        self.topics = topics  # The Bridge's Topics: the old binding's app, for its summary.

    def attach_topic_controls(self, ctx, job):
        """A finished turn's 换配置 and 回退 (cards/topic_actions.py topic_panel), at the bottom of its card."""
        if not job.progress or job.topic_controls_attached or not ctx.topic_id:
            return
        panel = topic_controls(self.harness, ctx, job.job_id)
        job.topic_controls_attached = bool(panel and self.cards.set_task_element(ctx, job, panel, at_bottom=True))

    def can_rewind(self, ctx):
        return can_rewind(self.harness, ctx)

    def attach_switch_controls(self, ctx, job):
        """An ended turn's 换配置 alone: failed, stopped or interrupted."""
        if (not job.progress or job.switch_controls_attached or job.topic_controls_attached
                or not ctx.topic_id or not ctx.options.get("harness_id") or not topic_traits(ctx).switch_config):
            return  # The butler's model is the settings', changed on the web page's 设置.
        job.switch_controls_attached = bool(self.cards.set_task_element(ctx, job, switch_panel(
            ctx.topic_id, job.job_id, ctx.options["harness_id"], ctx.options.get("binding_revision", 1)), at_bottom=True))

    def switch_handoff(self, ctx, history_snapshot, cancel=None, ready=None, note=None, show=None):
        """The first run(s) after a switch, until one has finished with a session (``settled``): the old model's
        summary, recent rounds in plain text (cut with ``capped`` after the turn's own message is taken out) and the
        transcript note. ``ready()``: whether the
        turn will start (app/turns/runs.py); a turn about to be refused does not wait for a summary first.
        ``note(text)``: a line in the task card's 执行过程 while the summary is asked for, and its outcome.
        ``show(element)``: the 交接 block above the task card's answer (cards/switch_form.py handoff_block, T647 E1:
        换引擎不断上下文 seen at a glance), while the summary is written and once handed over; none for a turn that
        will not start."""
        try:
            topic = read_topic(ctx)
        except (OSError, ValueError, KeyError):
            return history_snapshot, ""
        switches = topic.get("switches") or []
        if (not switches or latest_switch_revision(topic) != topic.get("binding_revision")
                or topic.get("harness_id") != self.harness.spec.name
                or settled(ctx, topic.get("binding_revision", 1))):
            return history_snapshot, ""
        try:
            path, rounds = write_transcript(ctx, topic)
        except OSError as exc:
            self.runtime.log(f"switch transcript unavailable: {type(exc).__name__}")
            return history_snapshot, ""
        switch = topic["switches"][-1]
        before, after = _binding_label(switch["from"]), _binding_label(switch["to"])
        starts = ready is None or bool(ready())  # Asked once: the summary and the block go by the same answer.
        summary, summary_path, why = self._summarize(
            ctx, topic, cancel, lambda: starts, note,
            waiting=lambda: _show(show, handoff_block(before, after, state="waiting")))
        kept = min(rounds, SUMMARY_ROUNDS if summary else HANDOFF_ROUNDS)
        rows = recent_rounds(ctx.history_path, SUMMARY_ROUNDS if summary else HANDOFF_ROUNDS) or history_snapshot
        if starts:  # A refused turn never starts: nothing was handed to anyone.
            stopped = why == "stopped" or (cancel is not None and cancel.is_set())
            _show(show, handoff_block(before, after, summary=summary, rounds=rounds, kept=kept,
                                      state="stopped" if stopped else "done", why=WHY_WORDS.get(why, why)))
        return rows, handoff_note(topic, path, rounds, summary, summary_path)

    def summary(self, ctx, topic, cancel=None, ready=None, note=None):
        """(text, file) of the old binding's handoff summary, made once per switch; ("", None) without one.
        Never raises, and never waits past the backend's own limit (backends/claude/handoff.py SUMMARY_SECONDS)."""
        return self._summarize(ctx, topic, cancel, ready, note)[:2]

    def _summarize(self, ctx, topic, cancel=None, ready=None, note=None, waiting=None):
        """``summary`` and why there is none: (text, file, why), ``why`` '' with one, else the reason the log line names
        (WHY_WORDS), "stopped", or the backend's outcome. ``waiting()``: called once the old model is asked."""
        switch = topic["switches"][-1]
        old, revision = switch.get("from") or {}, topic.get("binding_revision", 1)
        path = ctx.history_path.parent / "handoff" / f"summary-r{revision}.md"
        try:
            kept = path.read_text(encoding="utf-8").strip()
        except (OSError, ValueError):  # Not UTF-8 either: made again.
            kept = ""
        if kept:
            return kept, path, ""  # An earlier attempt at this first run made it.
        app = self.topics.apps.get(old.get("harness_id")) if self.topics is not None else None
        summarize = (app.backend.handoff_summary if app is not None and app.harness.context is not None
                     and provides(app.backend, app.harness.context, gates.HANDOFF_SUMMARY) else None)
        workdir = Path(str(old.get("workdir") or ctx.workdir))
        if not old.get("session_id"):
            why = "no session"
        elif not callable(summarize) or app.harness.context is None:
            why = "not supported"
        elif ready is not None and not ready():
            # Before refused_session: its card line says the rounds go to the new model, which a refused turn
            # never starts.
            why = "turn refused"
        elif refused := refused_session(ctx, app.spec.name, old["session_id"]):
            why = refused
        elif stopped := stopped_session(ctx, old["session_id"]):
            why = f"last turn {stopped}"
        elif "rewind_keep" in old:
            # Switched with a ↩️ 回退 pending (app/binding.py): a fork of the session's tip would summarize the
            # round the owner dropped (and the files it changed, maybe put back since) for the new model.
            why = "rewind pending"
        elif getattr(ctx, "device", "") or devices.is_device_value(old.get("workdir") or ""):
            why = "device"  # The old session is on the device; the summary would run on this machine.
        elif not workdir.is_dir():
            why = "workdir missing"
        elif unfitting := unfit(ctx.state_dir, old.get("harness_id") or app.spec.name,
                                old.get("model") or app.harness.context.model):
            why = unfitting
        else:
            why = ""
        if why:
            self.runtime.log(f"switch summary skipped topic={ctx.topic_id[:12]} from={old.get('harness_id')} {why}")
            if why in REFUSED:
                _say(note, REFUSED[why])
            return "", None, why
        base = app.harness.context
        target = dataclasses.replace(
            base, topic_id=ctx.topic_id, workspace_name=old.get("workspace") or ctx.workspace_name, workdir=workdir,
            history_path=ctx.history_path, session_path=ctx.history_path.parent / app.spec.session_filename,
            model=old.get("model") or base.model, effort=old.get("effort") or base.effort,
            options={**base.options, "harness_id": old.get("harness_id")})
        refused = start_refused(app.backend, target)
        if refused:
            self.runtime.log(f"switch summary skipped topic={ctx.topic_id[:12]} from={old.get('harness_id')} {refused}")
            _say(note, REFUSED[refused])
            return "", None, refused
        started = time.monotonic()
        _say(note, WAITING)
        if waiting is not None:
            waiting()
        try:
            text, outcome = summarize(target, old["session_id"], SUMMARY_PROMPT,
                                      cancel=cancel, run_id=f"handoff-r{revision}")
        except Exception as exc:  # noqa: BLE001 - the turn goes on with the plain rounds
            text, outcome = "", f"出错（{type(exc).__name__}）"
        text = str(text or "").strip()
        if text:
            _say(note, f"交接摘要写好了（{len(text)} 字），和最近 {SUMMARY_ROUNDS} 轮原文一起交给新模型。")
        elif outcome == "已停止" or (cancel is not None and cancel.is_set()):
            _say(note, STOPPED)  # The turn ends before the new Harness starts (app/turns/runs.py): no rounds go anywhere.
        else:
            _say(note, f"没拿到交接摘要（{outcome}），改为把最近 {HANDOFF_ROUNDS} 轮原文交给新模型。")
        if text:
            try:
                write_private_text(path, text + "\n")
            except OSError:
                path = None
        self.runtime.log(f"switch summary topic={ctx.topic_id[:12]} from={old.get('harness_id')}:{target.model} "
                         f"{outcome} chars={len(text)} {time.monotonic() - started:.1f}s")
        if text:
            return text, path, ""
        return "", None, "stopped" if outcome == "已停止" or (cancel is not None and cancel.is_set()) else str(outcome or "")
