"""网页本机文件预览、打开与历史消息编辑重发 (app/web_ops.py): local path sandbox, file preview/open, and history rewind-and-resend."""

from __future__ import annotations

import base64
import json
import mimetypes
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

from covey.app import binding, project_loop
from covey.core import history_storage, projects, queued_inputs, topic_gist, topic_memory, topics as core_topics, web_sync
from covey.core.butler import is_butler_root
from covey.core.history_storage import append_history
from covey.core.locks import topic_lock
from covey.core.session_state import clear_session_pointer
from covey.core.state import read_object, write_private_text
from covey.core.topics import remember_topic_message, topic_file

SAY_CHARS = 20000
PREFIX = web_sync.PREFIX


def resolve_local_path(raw: str, *, for_preview: bool) -> Path:
    raw_s = str(raw or "").strip()
    if not raw_s or len(raw_s) > 1024:
        raise ValueError("文件路径不合法")
    if raw_s.startswith("file://"):
        raw_s = unquote(urlsplit(raw_s).path)
    try:
        p = Path(raw_s).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"无法解析路径：{exc}") from exc
    home = Path.home().resolve()
    allowed_roots = (home, Path("/tmp").resolve(), Path("/private/tmp").resolve())
    if not any(p == root or root in p.parents for root in allowed_roots):
        raise ValueError("仅允许访问用户主目录或临时目录下的文件")
    if not p.exists():
        raise ValueError(f"文件不存在：{p.name}")
    if for_preview:
        parts_lower = {part.lower() for part in p.parts}
        name_lower = p.name.lower()
        blocked_dirs = {".ssh", ".gnupg", ".aws", ".kube", "keychains"}
        blocked_names = {
            ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519", "id_ecdsa",
            "web-openapi.key", "credentials.json", "secrets.json",
        }
        if (
            parts_lower & blocked_dirs
            or name_lower in blocked_names
            or name_lower == ".env"
            or name_lower.startswith(".env.")
            or p.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".jks"}
        ):
            raise ValueError("出于安全原因，禁止在线预览密钥或凭据类文件（可在本机打开查看）")
    return p


def file_preview(ops, payload: dict) -> str:
    if ops.runtime.access.is_owner(ops.runtime.owner_open_id or "") is not True:
        raise ValueError("只有主人能预览本机文件")
    p = resolve_local_path(payload.get("path"), for_preview=True)
    ext = p.suffix.lower()
    if p.is_dir():
        entries = []
        try:
            children = sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))[:200]
            for c in children:
                try:
                    st = c.stat()
                    entries.append({"name": c.name, "is_dir": c.is_dir(), "size": 0 if c.is_dir() else st.st_size})
                except OSError:
                    continue
        except OSError as exc:
            raise ValueError(f"无法读取目录：{exc}") from exc
        return json.dumps({
            "kind": "dir",
            "path": str(p),
            "name": p.name,
            "ext": "",
            "size": len(entries),
            "entries": entries,
        }, ensure_ascii=False)

    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ValueError(f"无法读取文件信息：{exc}") from exc

    image_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
    if ext in image_exts and size <= 512 * 1024:
        mime = mimetypes.guess_type(str(p))[0] or ("image/svg+xml" if ext == ".svg" else "image/png")
        data = p.read_bytes()
        b64 = base64.b64encode(data).decode("ascii")
        return json.dumps({
            "kind": "image",
            "path": str(p),
            "name": p.name,
            "ext": ext,
            "size": size,
            "mime": mime,
            "data_url": f"data:{mime};base64,{b64}",
        }, ensure_ascii=False)

    binary_exts = {
        ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
        ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt", ".parquet",
        ".db", ".sqlite", ".sqlite3", ".dmg", ".pkg", ".mp4", ".mov", ".mp3", ".wav", ".woff2", ".ttf",
    }
    max_bytes = 200 * 1024
    try:
        with p.open("rb") as fh:
            head = fh.read(max_bytes + 1)
    except OSError as exc:
        raise ValueError(f"无法读取文件：{exc}") from exc

    if ext in binary_exts or b"\x00" in head[:8192]:
        return json.dumps({
            "kind": "binary",
            "path": str(p),
            "name": p.name,
            "ext": ext,
            "size": size,
        }, ensure_ascii=False)

    truncated = len(head) > max_bytes
    raw_bytes = head[:max_bytes]
    text = raw_bytes.decode("utf-8", errors="replace")
    if truncated and "\n" in text:
        text = text.rsplit("\n", 1)[0]
    total_lines = text.count("\n") + (1 if text else 0)
    return json.dumps({
        "kind": "text",
        "path": str(p),
        "name": p.name,
        "ext": ext,
        "size": size,
        "total_lines": total_lines,
        "truncated": truncated,
        "content": text,
    }, ensure_ascii=False)


def file_open(ops, payload: dict) -> str:
    if ops.runtime.access.is_owner(ops.runtime.owner_open_id or "") is not True:
        raise ValueError("只有主人能在本机打开文件")
    p = resolve_local_path(payload.get("path"), for_preview=False)
    reveal = bool(payload.get("reveal"))
    cmd = ["open", "-R", str(p)] if reveal else ["open", str(p)]
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise ValueError(f"调用本机打开失败：{exc}") from exc
    return f"已在访达显示 {p.name}" if reveal else f"已在本机打开 {p.name}"


def edit_resend(ops, state, chat, row: dict, payload: dict) -> str:
    """截断话题 history.jsonl 至指定用户消息 seq 之前，清空后端原生 session，再用修改后的内容重新开始这一轮。"""
    if ops.runtime.access.is_owner(ops.runtime.owner_open_id or "") is not True:
        raise ValueError("只有主人能编辑历史消息并重跑")
    topic = str(row.get("topic_key") or "")
    text = str(payload.get("text") or "").strip()
    seq = payload.get("seq")
    if not text:
        raise ValueError("修改后的内容不能为空")
    if len(text) > SAY_CHARS:
        raise ValueError(f"话太长（超过 {SAY_CHARS} 字）")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ValueError("缺少有效的历史消息序号 seq")
    if is_butler_root(topic, chat):
        raise ValueError("大厅暂不支持回退历史消息重跑")
    if projects.lead_record(state, topic, chat):
        raise ValueError("专项负责人对话暂不支持回退历史消息重跑")

    app, ctx = ops.topic(state, chat, topic)
    message = PREFIX + str(row.get("op_id"))
    owner = ops.runtime.owner_open_id or ""
    remember_topic_message(state, topic, chat, message)
    where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    if where.topic_id != topic:
        raise ValueError("这个话题现在不能收话")

    from covey.app import session_recovery

    hist_path = Path(where.history_path)
    tdir = hist_path.parent
    # Serialize the rewind's local disk mutations against concurrent submissions/switches (topic_lock before LOCK).
    with topic_lock(where):
        topic_jobs = ops.runtime.jobs.topic_jobs(topic, chat)
        if any(app.steering.steer_stage(j) != "ended" for j in topic_jobs):
            raise ValueError("本话题还有正在运行或排队的任务，请先停止后再修改历史消息重跑")

        # The rows before it, the row itself and how many go: one look and one write of the main file, under the history's
        # lock, the archive left as it is; nothing is cut unless the row is the owner's (core/history_storage.py cut_history).
        try:
            kept_dicts, _, dropped_count = history_storage.cut_history(hist_path, seq, role="user")
        except history_storage.NotThatRole:
            raise ValueError("只能修改你发出的历史消息") from None
        cutoff_time = None
        for prev_row in reversed(kept_dicts):
            ts = core_topics.epoch_seconds(str(prev_row.get("time") or "")) if hasattr(core_topics, "epoch_seconds") else None
            if ts is None:
                from covey.core.state import epoch_seconds as _epoch_s
                ts = _epoch_s(str(prev_row.get("time") or ""))
            if ts is not None:
                cutoff_time = ts
                break
        if cutoff_time is None and not kept_dicts:
            cutoff_time = 0.0

        session_candidates = {
            tdir / "codex_session_id",
            tdir / "agy_session_id",
            tdir / "claude_session_id",
            tdir / "gemini_session_id",
            tdir / "pi_session_id",
            tdir / "dsh_session_id",
            tdir / "deepseek_session_id",
            tdir / "maso_session_id",
        }
        if getattr(where, "session_path", None):
            session_candidates.add(Path(where.session_path))
        apps_map = getattr(getattr(ops.env, "topics", None), "apps", None) or {}
        for each in apps_map.values():
            fname = getattr(getattr(each, "spec", None), "session_filename", "")
            if fname:
                session_candidates.add(tdir / fname)
        prev_sid = ""
        for sp in sorted(session_candidates):
            # Under the pointer's lock, its revision moved on (core/session_state.py): a turn that read it cannot put it
            # back, as a bare unlink let one (T86 体检第 3 条).
            try:
                if sp.is_file():
                    old_sid = clear_session_pointer(sp)
                    prev_sid = prev_sid or old_sid
            except (OSError, ValueError):
                pass
        # Discard stale side-state from the truncated future trajectory so it cannot leak back into the rerun.
        (tdir / "handoff" / "rollover.json").unlink(missing_ok=True)
        (tdir / "compact-next.json").unlink(missing_ok=True)
        if cutoff_time is not None:
            gist = topic_gist.read(state, topic)
            if gist:
                gist_at = float(gist.get("updated_at") or 0)
                if gist_at <= 0 or gist_at > cutoff_time + 1.0:
                    topic_gist.path(state, topic).unlink(missing_ok=True)
            topic_memory.delete_after(state, topic, cutoff_time + 1.0)
        session_recovery.record_rewind(
            hist_path, seq=seq, dropped=dropped_count, prev_session_id=prev_sid, cutoff_time=cutoff_time
        )

        t_path = topic_file(state, topic)
        if t_path.is_file():
            with core_topics.LOCK, core_topics._LOCK:
                tdata = read_object(t_path)
                origin = tdata.get("origin")
                if isinstance(origin, dict) and origin.get("codex_session_id"):
                    origin["prev_codex_session_id"] = origin.pop("codex_session_id")
                    write_private_text(t_path, json.dumps(tdata, ensure_ascii=False, indent=2) + "\n")

        # 舍去被修改消息之后的待发队列（属于旧轨迹）
        for q_item in queued_inputs.list_items(state, topic):
            queued_inputs.remove_item(state, topic, str(q_item.get("id") or ""))

    # Network-bearing question retirement runs outside topic_lock (rules 1 & 2).
    if ops.asking(state, chat, topic):
        binding.retire_open_questions(
            ops.env.topics, app, ctx, chat, reason="rewound", job_status="cancelled", by="web",
            message="已在网页上回退并修改历史消息重跑",
        )

    project_loop.heard(state, topic, text)
    append_history(
        where.history_path,
        "user",
        text,
        {"message_id": message, "chat_id": chat, "edited_from_seq": seq, **({"sender_id": owner} if owner else {})},
    )
    from covey.app.submission import HarnessChanged
    from covey.app.topics import RetiredHarness
    try:
        queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner)
    except HarnessChanged:
        try:
            lead = projects.lead_record(state, topic, chat)
            app = ops.lead_app(state, lead) if lead else ops.topic(state, chat, topic)[0]
            where = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
            if where.topic_id != topic:
                raise ValueError("这个话题现在不能收话") from None
            queued = app.submission.enqueue_chat_job(where, text, chat, message, prompt_content=text, sender_id=owner)
        except (HarnessChanged, RetiredHarness):
            raise ValueError("话题配置已变化，本轮未入队，请重新发送") from None
    if queued is None:
        raise ValueError("已回退历史但未能启动新一轮，请重新发送")
    if ops.on_touch is not None:
        ops.on_touch(topic)
    ops.runtime.log(f"web edit_resend topic={topic[-8:]} seq={seq} dropped={dropped_count} job=#{queued.job_id}")
    return f"已舍去之后 {max(0, dropped_count - 1)} 条记录并按新内容重跑（#{queued.job_id}）"
