"""Who said a topic's owner line and the words the web page shows for it (docs/web.md, data contract v11 ``by``
and ``display``). A topic's history keeps each line as its model was sent it: the Bridge's headings ("用户补充回答：", "【用户
编辑了刚才的消息】……") and lines the owner never wrote (work the butler or a project's lead handed on in its own words, an answer
the butler or the lead gave for him) read there as his. The page shows them as the cards do: who said it, and the words.

- ``by``: ``owner``, ``butler`` or ``lead`` (BY); ``via``: ``butler`` or ``lead`` for the owner's own words one of them handed on.
- ``display``: the words without the headings, only when they differ from the line; ``edited`` for an edit of his message;
  an answer's line also gets its ``answers`` ({question, choice}) when the question record did not give them, and ``note``,
  what was written beside the choices.

``Origins`` reads the butler's request records (core/butler_opened.py) and job records once per message id; the rest is pure."""
from __future__ import annotations

import functools
import re
from pathlib import Path

from covey.app.answers import ANSWER_START, FEEDBACK_START, SKIPPED, answer_parts
from covey.app.butler import butler_handoff
from covey.app.steer.source_watch import EDIT_HEAD, RECALL_HEAD
from covey.app.web import web_images
from covey.core import butler_opened, night_auto_advance, projects, triage, turn_source
from covey.core.attachments import ATTACHMENTS_HEADER, FAILED_HEADER, redact_inline_attachments
from covey.core.jobs import find_job_record
from covey.core.text import cut

BY = ("owner", "butler", "lead", "auto")
NOT_ANSWERED = "没答"
HANDED = "main-"  # The message ids of the butler's and the leads' hand-ons (app/butler/butler_topics.py, app/butler/butler_projects.py project_send).
LEAD_NOTE = "（负责人按专项记忆替用户答的）"  # app/project/triage.py NOTE: an answer the lead gave.
LEAD_NOTES = (LEAD_NOTE, "（负责人按专项记忆替主人答的）")  # With the words of answers given before T1227.
BUTLER_NOTE = "（管家按用户的话代答）"  # app/butler/butler_tools.py PROXY_NOTE: an answer the butler gave on the owner's words.
BUTLER_NOTES = (BUTLER_NOTE, "（管家按主人的话代答）")  # With the words of answers given before T1227.
FIX = re.compile(r"^（(?:用户|主人)纠正负责人替答的那一条：(.*?)）", re.S)  # app/project/triage.py correct: the owner corrects the lead's answer.
CHOICE_CHARS = 60
# The line an answer's files become on the page (web_images.scrub of its attachments block, app/answers.py answer_message puts
# the block after the last answer): "附件：图片 1 张、文件 1 个", "附件：1 个下载失败".
FILES_LINE = re.compile(r"附件：(?:图片 \d+ 张|文件 \d+ 个|\d+ 个下载失败)[^\n]*")
QUOTE_CHARS = 8000
CARD_FALLBACK_DISPLAY = "转发了一条卡片消息"
_FONT_TAG = re.compile(r"</?font(?:\s[^>]*)?>", re.I)
_EDIT_HEAD = re.compile(r"^" + re.escape(EDIT_HEAD).replace("用户", "(?:用户|主人)", 1))
_EDIT_HEAD_ANY = re.compile(re.escape(EDIT_HEAD).replace("用户", "(?:用户|主人)", 1))
_UPGRADE_LINE = re.compile(r"请升级至最新版本客户端[，,]?\s*以查看内容[。.]?")
_REPLY_SECTION = re.compile(r"(?:^|\n)[ \t]*(回复上下文|话题起始消息（背景参考）)[：:]\s*")
_STOP_SECTION = re.compile(
    r"(?:^|\n)[ \t]*(?:" + "|".join(re.escape(h) for h in (ATTACHMENTS_HEADER, FAILED_HEADER))
    + r"|提及信息[：:]|消息中有 \d+ 个飞书文档链接|群里前面的消息|用户原话|用户随后补充|用户在任务开始前补充[：:])"
)
_FORWARD_LEAD = re.compile(r"(?:合并转发消息，共 \d+ 条记录|收到一条合并转发消息)")
_META_ID_LINE = re.compile(r"^-\s*(?:parent_id|root_id|thread_id)\s*:")
_TOPIC_ROOT_BOILERPLATE = "飞书话题中的 parent_id 可指向话题起始消息"
_REPLIED_PREFIX = ("被回复消息：发送者 ", "话题起始消息：发送者 ")
_META_TYPE_TS = re.compile(r"，(?:类型|时间戳)\s*`[^`]+`")
_OPAQUE_USER = re.compile(r"^user\s*\([0-9a-f]{6,16}\)$", re.I)
_OTHER_USER = re.compile(r"^user\s*\([0-9a-f]{6,16}[，,]\s*非用户本人\)$", re.I)
_NAMED_OTHER = re.compile(r"^(.+?)\s*\([0-9A-Za-z_-]{6,16}[，,]\s*非用户本人\)$")  # "张三 (12345678，非用户本人)": his name.
_FORWARD_TS = re.compile(r"[　\s]+时间戳：\S+")
_UNUSEFUL_QUOTE = re.compile(r"^(?:-\s*被回复消息获取失败：|\[被回复消息无可提取文本\]$)")


def _stamped_origin(record) -> tuple[str, str] | None:
    """Resolve ``(by, via)`` from a job record's ``turn_source`` when it is a relay or lead hand-on."""
    found = turn_source.kind(record) if record else turn_source.LEGACY
    if found == turn_source.LEAD:
        return "lead", ""
    if found != turn_source.RELAY:
        return None
    if turn_source.level(record) != turn_source.LEVEL_OWNER:
        return "butler", ""
    via = turn_source.via(record)
    return "owner", via if via in ("butler", "lead") else "butler"  # The page names who handed it on, not the entry.


class Origins:
    """Who wrote a hand-on (a ``main-`` message): {message id: (by, via)}, read once each. Its request record names the
    butler job or the lead's job that made it; the butler's job answering a message of the owner's means the words handed
    on are his (app/butler/butler_handoff.py shown), else they are the job's own. A lead's are its own whatever its turn answers
    (its record's ``by``, app/butler/butler_topics.py said_by); one recorded before T856 without it handed on the owner's words
    when its turn answered his message, and its line still has them: his, as the page had it."""

    def __init__(self, state, chat) -> None:
        self.state, self.chat = Path(state), str(chat or "")
        self.known = {}
        self.origin_mids = {}

    def of(self, message_id) -> tuple:
        message_id = str(message_id or "")
        if message_id not in self.known:
            if len(self.known) > 2048:
                self.known.clear()
            self.known[message_id] = self.read(message_id)
        return self.known[message_id]

    def origin_message_id(self, message_id) -> str:
        """The owner's original message id behind a hand-on ``main-*`` row, including steers that have no job record."""
        message_id = str(message_id or "")
        if not message_id:
            return ""
        if message_id not in self.origin_mids:
            if len(self.origin_mids) > 2048:
                self.origin_mids.clear()
            from covey.app.butler.relay_targets import said_message

            found = ""
            job = find_job_record(self.state, message_id)
            if job:
                found = str(turn_source.origin(job).get("message_id") or "")
            if not found and message_id.startswith(HANDED):
                record = butler_opened.by_token(self.state, message_id[len(HANDED):])
                found = str(record.get("origin_message_id") or "")
                if not found and record.get("job_key"):
                    found = str(said_message(self.state, str(record["job_key"]), record.get("message")) or "")
            self.origin_mids[message_id] = found
        return self.origin_mids[message_id]

    def stamped(self, message_id) -> tuple | None:
        """(by, via) of a hand-on whose job record carries a ``turn_source`` of a relay or a lead's (core/turn_source.py): a
        lead's is the lead's; a relay is the owner's when it carries his message (``level``), shown through ``via`` (the
        butler's unless it says a lead), else the butler's. None for a record without one: ``read`` goes on as before."""
        return _stamped_origin(find_job_record(self.state, message_id))

    def read(self, message_id) -> tuple:
        from covey.app.butler.relay_targets import butler_job_owner_message

        found = self.stamped(message_id)
        if found is not None:
            return found
        record = butler_opened.by_token(self.state, message_id[len(HANDED):])
        if record.get("by") == "lead":
            return "lead", ""  # A lead's own words, even once its job's record or its project is gone.
        key = str(record.get("job_key") or "")
        job = find_job_record(self.state, key) if key else None
        if not job:
            return "owner", ""  # Its records are gone: the line stays the owner's, as the page had it.
        role = "lead" if projects.is_lead_topic(self.state, str(job.get("topic_id") or ""), job.get("chat_id") or self.chat) else "butler"
        is_owner = bool(butler_job_owner_message(self.state, key)) or turn_source.level(job) == turn_source.LEVEL_OWNER
        return ("owner", role) if is_owner else (role, "")


def clean_card_markup(text: str) -> str:
    """Remove raw Feishu card <font> tags and zero-width characters without altering plain Markdown."""
    raw = str(text or "")
    if not raw:
        return ""
    cleaned = _FONT_TAG.sub("", raw)
    if "\u2060" in cleaned or "\u200b" in cleaned or "\ufeff" in cleaned or "\u00a0" in cleaned:
        cleaned = cleaned.replace("\u2060", "").replace("\u200b", "").replace("\ufeff", "").replace("\u00a0", " ")
    return cleaned


def _handoff_materials(prompt: str) -> str:
    """Extract only the ``随附材料（不是用户的指令）：`` quoted blocks from a butler handoff prompt."""
    text = str(prompt or "")
    if not text.startswith(butler_handoff.NOTE) or butler_handoff.MATERIAL_HEAD not in text:
        return ""
    blocks: list[list[str]] = []
    inside = False
    for line in text.split("\n"):
        if line == butler_handoff.MATERIAL_HEAD:
            blocks.append([])
            inside = True
        elif inside and line.startswith(">"):
            blocks[-1].append(line[1:].removeprefix(" "))
        else:
            inside = False
    parts = ["\n".join(lines).strip() for lines in blocks]
    return "\n\n".join(part for part in parts if part)


@functools.lru_cache(maxsize=web_images.TEXTS_KEPT)
def _clean_quote_text(raw: str) -> tuple[str, str]:
    """Clean quoted/forwarded context for display, returning ``(label, clean_text)``. Kept by its words: a running lead's
    history is built again every second (web_images.TEXTS_KEPT)."""
    text = clean_card_markup(web_images.scrub(redact_inline_attachments(raw))).strip()
    if not text:
        return "", ""
    # Strip trailing non-quote Bridge sections (mentions, doc-link hints, attachment headers).
    text = _STOP_SECTION.split(text, 1)[0].strip()
    if not text:
        return "", ""
    lines: list[str] = []
    sender_note = ""
    is_forward = "合并转发消息" in text
    is_topic_root = False
    for raw_line in text.split("\n"):
        stripped = raw_line.strip()
        if stripped in ("回复上下文：", "回复上下文:"):
            continue
        if stripped in ("话题起始消息（背景参考）：", "话题起始消息（背景参考）:"):
            is_topic_root = True
            continue
        if _META_ID_LINE.match(stripped) or stripped.startswith(_TOPIC_ROOT_BOILERPLATE):
            continue
        if _UPGRADE_LINE.fullmatch(stripped) or _UNUSEFUL_QUOTE.match(stripped):
            continue
        if stripped.startswith(_REPLIED_PREFIX):
            if not is_forward:
                who = _META_TYPE_TS.sub("", stripped.split("：发送者 ", 1)[1]).strip()
                named = _NAMED_OTHER.fullmatch(who)
                if _OTHER_USER.fullmatch(who):
                    sender_note = "对方消息："
                elif named:
                    sender_note = f"{named.group(1)}："
                elif who and who != "用户" and not _OPAQUE_USER.fullmatch(who):
                    sender_note = f"{who}："
            continue
        lines.append(_FORWARD_TS.sub("", raw_line))
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if not cleaned:
        return "", ""
    if sender_note and not cleaned.startswith(sender_note):
        cleaned = f"{sender_note}\n{cleaned}"
    if len(cleaned) > QUOTE_CHARS:
        cleaned = cleaned[:QUOTE_CHARS - 1].rstrip() + "…"
    label = ("引用合并转发" if is_forward and ("回复上下文" in raw or is_topic_root)
             else "合并转发" if is_forward
             else "话题起始消息" if is_topic_root
             else "引用消息")
    return label, cleaned


def extract_quote(row, *, prompt: str = "", shown: str = "", include_topic_root: bool = False) -> dict | None:
    """Extract quoted or forwarded context hidden behind a short display line or butler handoff prompt."""
    content = str(row.get("content") or "")
    display = str(row.get("display_content") or "")
    candidate = ""
    material = _handoff_materials(prompt)
    if material:
        candidate = material
    elif display:
        if display.lstrip().startswith("[合并转发") and _FORWARD_LEAD.match(content.lstrip()):
            typed = "\n".join(line for line in display.split("\n") if not line.lstrip().startswith("[合并转发")).strip()
            base = _STOP_SECTION.split(content, 1)[0].strip()
            candidate = base[:-len(typed)].strip() if typed and base.endswith(typed) else base
        else:
            match = _REPLY_SECTION.search(content)
            if match and (match.group(1) == "回复上下文" or include_topic_root):
                candidate = content[match.start():].lstrip("\n")
    if not candidate:
        return None
    label, text = _clean_quote_text(candidate)
    if not text:
        return None
    shown_norm = " ".join(str(shown or "").split())
    text_norm = " ".join(text.split())
    if not text_norm or (shown_norm and text_norm in shown_norm):
        return None
    return {"label": label, "text": text}


def _strip_upgrade_placeholder(text: str, has_quote: bool) -> str:
    """Drop redundant Feishu card downgrade placeholder lines when real text or a quote is present."""
    if has_quote and text.strip() == web_images.CARD_PLACEHOLDER_WORD:
        return CARD_FALLBACK_DISPLAY
    if "请升级至最新版本客户端" not in text:
        return text
    lines = text.split("\n")
    kept = [line for line in lines if not _UPGRADE_LINE.fullmatch(line.strip())]
    if len(kept) == len(lines):
        return text
    non_empty = [line for line in kept if line.strip()]
    substantive = [line for line in non_empty if not line.strip().startswith("附件：")]
    if substantive:
        return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    if has_quote:
        attach = "\n".join(non_empty)
        return f"{CARD_FALLBACK_DISPLAY}\n{attach}" if attach else CARD_FALLBACK_DISPLAY
    return text


def said(row, record=None, origins=None, *, prompt: str = "", include_topic_root: bool = False, job=None) -> dict:
    """The fields the page reads of the owner line ``row`` (a history row): {by, via?, display?, edited?, answers?, note?, quote?}.
    ``record``: the question record an answer's line answers (``answer_record``), None when it is not one or none matched;
    ``origins``: an ``Origins`` for the hand-ons (without it, a hand-on is the owner's); ``prompt``: the paired task's
    prompt_text so handoff attached materials can be shown as a quote without leaking Bridge instructions or local paths;
    ``job``: the paired task record when owned by ``row``, so requeued or structured hand-ons keep their ``by``/``via``."""
    raw_body = row["display_content"] if row.get("display_content") else row.get("content")
    body = str(raw_body or "")
    message_id = str(row.get("message_id") or "")
    text = body.lstrip()
    override_head = next((head for head in night_auto_advance.OVERRIDE_NOTICES if text.startswith(head)), "")
    text = text[len(override_head):].lstrip("\n") if override_head else text
    out = {"by": "owner"}
    special = True
    if text.startswith(ANSWER_START):
        out.update(answer_view(text, record))
    elif text.startswith(FEEDBACK_START):
        out["display"] = "没答，补充：" + text[len(FEEDBACK_START):].strip()
        out["by"] = answered_by(text, record)
    elif (edited := _EDIT_HEAD.match(text)) is not None:
        out["display"], out["edited"] = text[edited.end():].strip(), True
    elif text.startswith(RECALL_HEAD):
        out["display"] = "撤回了刚才那条补充" + (("：" + text.split("：", 1)[1]) if "：" in text else "")
    elif (found := FIX.match(text)) is not None:
        out["display"] = f"纠正负责人替你答的「{cut(found[1], CHOICE_CHARS)}」：{text[found.end():].strip()}"
    else:
        special = False
    origin = _stamped_origin(job) if job is not None else None
    if origin is None and message_id.startswith(HANDED) and origins is not None:
        origin = origins.of(message_id)
    if origin is not None:
        by, via = origin
        if not special:
            out["by"] = by
            if via:
                out["via"] = via
        elif out.get("by", "owner") == "owner":
            # A handed-on answer/feedback/edit/recall/fix keeps its parsed display and owner authorship while marking who relayed it.
            relayer = via or (by if by in ("butler", "lead") else "")
            if relayer:
                out["via"] = relayer
    if "display" not in out and (edited_any := _EDIT_HEAD_ANY.search(text)) is not None:
        # A line that carries the owner's message and, after it, his edit of it (a hand-on of a message he edited while the
        # butler read it): the page shows the edited text alone, marked edited; the line itself is what the
        # model was sent and is not changed.
        out["display"], out["edited"] = text[edited_any.end():].strip(), True
    shown = clean_card_markup(out["display"] if "display" in out else body)
    quote = extract_quote(row, prompt=prompt, shown=shown, include_topic_root=include_topic_root)
    shown = _strip_upgrade_placeholder(shown, quote is not None)
    if shown != body or "display" in out:
        out["display"] = shown
    if quote is not None:
        out["quote"] = quote
    if out.get("display") == body:
        out.pop("display")
    return out


def answer_view(text, record) -> dict:
    """An answer's line: who answered, its choices as one line (``display``), what was written beside them (``note``) and
    the line of the files that came with it (``attachments``, data contract v100), apart from the choices so the page draws
    them under its table as a say's: none when the files were the whole answer (its written answer, or its 补充说明 when
    every question was left, is that line already: app/answers.py answer_fields, skip_all_fields)."""
    questions = [str(q.get("question") or "") for q in (record or {}).get("questions") or () if isinstance(q, dict)]
    parts = answer_parts(text, questions)
    last = max((index for index, (kind, _) in enumerate(parts) if kind == "answer"), default=-1)
    before, _, tail = parts[last][1].rpartition("\n") if last >= 0 else ("", "", "")
    # An answer written in Feishu with an image saves its words with the line already ("看这个\n附件：图片 1 张", the message's
    # display text): it stays the answer's, as the record's answers the page draws have it.
    saved = "\n".join(str(part) for value in ((record or {}).get("answers") or {}).values() if isinstance(value, dict)
                      for part in value.get("answers") or ())
    files = FILES_LINE.fullmatch(tail.strip()) if before.strip() and tail.strip() not in saved else None
    if files:
        parts[last] = ("answer", before.strip())
    pairs, notes, question = [], [], ""
    for kind, words in parts:
        if kind == "question":
            question = words
        elif kind == "answer":
            given = [part for part in words.split("；") if part.strip() and part.strip() != SKIPPED]
            pairs.append({"question": question[:500], "choice": "、".join(given)[:500] or NOT_ANSWERED})
            question = ""
        elif kind == "note":
            for note in LEAD_NOTES + BUTLER_NOTES:
                words = words.replace(note, "")
            words = "\n".join(line for line in words.split("\n")
                              if not night_auto_advance.NOTE_START.match(line.strip())).strip()
            if words:
                notes.append(words)
    out = {"by": answered_by(text, record)}
    if pairs:
        choices = [pair["choice"] for pair in pairs]
        given = [choice for choice in choices if choice != NOT_ANSWERED]
        line = (f"答了 {len(pairs)} 题：" + "；".join(cut(choice, CHOICE_CHARS) for choice in choices) if given
                else "没答" if notes else f"{len(pairs)} 题都没答")
        out["answers"] = pairs
    else:
        line = "回答了问题"
    if notes:
        out["note"] = "\n\n".join(notes)
    out["display"] = line + (("，补充：" if line == "没答" else "\n补充：") + out["note"] if notes else "")
    # Files sent with nothing written are their own 补充说明 when every question is left (skip_all_fields): shown once, as the note.
    if files and files[0] not in notes:
        out["attachments"] = [files[0]]
        out["display"] += "\n" + files[0]
    return out


def answered_by(text, record) -> str:
    """Who answered: night auto-advance, the lead (the question triage, app/project/triage.py), the butler
    (question_answer, on the owner's words), or the owner; the question record says it when there is one, else the note."""
    record = record or {}
    if night_auto_advance.auto_answered(record) or night_auto_advance.NOTE_START.search(str(text or "")):
        return "auto"
    event = str(record.get("answer_event") or "")
    if triage.state(record) == triage.ANSWERED or event.startswith("lead-") or any(note in text for note in LEAD_NOTES):
        return "lead"
    if event.startswith(HANDED) or str(record.get("supplement") or "").startswith(BUTLER_NOTES) or any(note in text for note in BUTLER_NOTES):
        return "butler"
    return "owner"


def answer_record(row, questions, taken=None):
    """The question record an answer's (or feedback's) line ``row`` answers, of the topic's ``questions``: the newest one
    asked before the line whose first question the line begins with; None for another line or none matched. ``taken``:
    the tokens matched to earlier lines (a set this adds to), so two answers to the same questions get one record each."""
    from covey.core.state import epoch_seconds

    text = str(row.get("content") or "").lstrip()
    override_head = next((head for head in night_auto_advance.OVERRIDE_NOTICES if text.startswith(head)), "")
    text = text[len(override_head):].lstrip("\n") if override_head else text
    if text.startswith(ANSWER_START):
        first = text[len(ANSWER_START):].lstrip("\n").split("\n", 1)[0].strip()
    elif text.startswith(FEEDBACK_START):
        first = ""
    else:
        return None
    at = epoch_seconds(row.get("time")) or 0
    found = None
    for record in questions:
        asked = record.get("questions") or ()
        head = str(asked[0].get("question") or "").strip() if asked and isinstance(asked[0], dict) else ""
        if not record.get("answers") or (taken is not None and record.get("token") in taken):
            continue
        if first and head.split("\n", 1)[0].strip() != first:
            continue
        if not first and record.get("response_kind") != "feedback":
            continue
        made = float(record.get("created_at") or 0)
        if at and made > at + 1:
            continue
        if found is None or made >= float(found.get("created_at") or 0):
            found = record
    if found is not None and taken is not None:
        taken.add(found.get("token"))
    return found
