"""What a card keeps of a reply too long for it, and Markdown exported as a Feishu cloud document when the owner asks for it.

``brief`` (a reply's opening and every part that asks the owner) is what app/artifacts.py ``over_page_fallback`` puts on
the card of a reply past its pages, which goes as a file. ``export_markdown_doc`` imports Markdown once as the bot (`lark-cli drive +import --type docx`) into a folder of the
day under a root folder of the bot's cloud space shared with the owner: the web page's 分享这条对话 (app/web/web_ops.py
``share_doc``) and a note's bot copy. It calls Feishu, so never under a record's lock (rule 1).

A long reply no longer goes into a cloud document by itself (长回答, retired: docs/legacy.md): its one-screen digest goes
out beside the full draft (app/turns/reply_polish.py). The folder and documents it made stay where they are."""
from __future__ import annotations

import re
import time

from covey.core import rich_md
from covey.core.rich_md import card_markdown
from covey.core.state import private_folder, private_staging, read_for_write, read_object, write_json, write_private_text

SHORT = 16  # An opening of fewer characters (a heading, "结论：") takes the next part in too.
OPENING = 600  # An opening longer than this is cut after its paragraphs (a reply with no headings).
DAYS_KEPT = 7  # Day folders share-folder.json remembers.
STATE = "reply-docs"
IMPORT_SECONDS = 90
# A part that asks the owner something goes on the card too, wherever it is in the reply.
ASKS = re.compile(r"待你?确认|待你?定|要你定|要你决定|需要你|待定项|待决定|你来定|请你?确认|待回答")
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^#{1,6}\s+\S")


def size(text) -> int:
    """Characters of ``text``, spaces and line ends left out."""
    return len("".join(str(text or "").split()))


def _lines(text):
    """(line, in a code block) of each line of ``text``."""
    fenced = False
    for line in str(text or "").replace("\r\n", "\n").split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
            yield line, True
            continue
        yield line, fenced


def parts(text) -> list:
    """(heading, body) of each part of ``text``: a part starts at a heading (``#`` … outside code), the first one with
    no heading ('') when the text does not start with one."""
    found, heading, body = [], "", []
    for line, fenced in _lines(text):
        if not fenced and _HEADING.match(line):
            if heading or "".join(body).strip():
                found.append((heading, "\n".join(body).strip("\n")))
            heading, body = line, []
        else:
            body.append(line)
    if heading or "".join(body).strip():
        found.append((heading, "\n".join(body).strip("\n")))
    return found


def _joined(part) -> str:
    heading, body = part
    return "\n".join(piece for piece in (heading, body) if piece)


def _sentences(paragraph) -> str:
    """The sentences of ``paragraph`` that fit in OPENING characters (at least one's first OPENING), then "…"."""
    room, at = OPENING, 0
    for end in re.finditer(r"[。！？!?；;]|\n", paragraph):
        if size(paragraph[:end.end()]) > room:
            break
        at = end.end()
    if not at:
        at = len(paragraph)
        while size(paragraph[:at]) > room:
            at -= max(1, (size(paragraph[:at]) - room) // 2)
    return paragraph[:at].rstrip() + "…"


def _cut(text) -> str:
    """``text`` cut after its paragraphs once they pass OPENING characters (a first one longer than that after its
    sentences that fit), "…" after when anything was left out."""
    taken, used = [], 0
    paragraphs = [piece for piece in re.split(r"\n\s*\n", text) if piece.strip()]
    for paragraph in paragraphs:
        if used + size(paragraph) > OPENING:
            if not taken or used < OPENING // 2:
                lines = paragraph.split("\n")
                head = lines[0] if _HEADING.match(lines[0]) and len(lines) > 1 else ""
                rest = "\n".join(lines[1:]) if head else paragraph
                taken.append("\n".join(piece for piece in (head, _sentences(rest)) if piece))
                return "\n\n".join(taken)
            break
        taken.append(paragraph)
        used += size(paragraph)
    return "\n\n".join(taken) + ("\n\n…" if len(taken) < len(paragraphs) else "")


def brief(text) -> str:
    """What the card of a reply that went as a file says of it: its opening part (the next one too when the opening
    is only a heading or a few words), cut after OPENING characters, and every part whose heading asks the owner
    (ASKS), in the reply's order."""
    found = parts(rich_md.ui_summaries(rich_md.figure_captions(text)))  # Figures and ui blocks in words: a cut never halves one.
    if not found:
        return ""
    opening = [0]
    if size(found[0][1]) < SHORT and len(found) > 1:
        opening.append(1)
    asks = [at for at, (heading, _) in enumerate(found) if at not in opening and ASKS.search(heading)]
    shown = [_cut("\n".join(_joined(found[at]) for at in opening))] + [_joined(found[at]) for at in asks]
    return "\n\n".join(piece for piece in shown if piece.strip())


def _share_folder(state_dir, profile, owner_id, folder_name, log) -> str:
    """Today's folder under ``folder_name`` (shared with ``owner_id``), each created once and remembered."""
    from covey.feishu.drive import drive_call

    folder_file = private_staging(state_dir, STATE) / "share-folder.json"
    saved = read_for_write(folder_file)
    if not saved.get("root"):
        data = drive_call(profile, "+create-folder", "--name", folder_name, log=log)
        saved = {"root": data["folder_token"], "url": data.get("url", ""), "days": {}}
        write_json(folder_file, saved, ensure_ascii=False)
    if saved.get("owner") != owner_id:
        drive_call(profile, "+member-add", "--token", saved["root"], "--type", "folder", "--member-type", "openid",
                   "--member-id", owner_id, "--perm", "full_access", "--yes", log=log)
        saved["owner"] = owner_id
        write_json(folder_file, saved, ensure_ascii=False)
    today = time.strftime("%Y-%m-%d", time.localtime())
    days = dict(saved.get("days") or {})
    if not days.get(today):
        data = drive_call(profile, "+create-folder", "--name", today, "--folder-token", saved["root"], log=log)
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - DAYS_KEPT * 86400))
        days = {day: tok for day, tok in days.items() if day >= since}
        days[today] = data["folder_token"]
        saved["days"] = days
        write_json(folder_file, saved, ensure_ascii=False)
    return days[today]


def export_markdown_doc(state_dir, profile, markdown, *, title, log, folder_name="Covey 分享文档", owner=("", "")) -> dict:
    """Export arbitrary Markdown (e.g. selected web conversation turns) as a new Feishu cloud docx under a dedicated
    folder shared with the owner. Returns ``{url, token, title}``; raises ValueError with a plain Chinese reason on failure."""
    from covey.feishu.drive import drive_call

    owner_id = str((owner[0] if owner else "") or read_object(state_dir / "owner-chat.json").get("owner") or "")
    if not owner_id:
        raise ValueError("还没识别到用户身份，暂时无法生成飞书文档")
    if not profile:
        raise ValueError("机器人配置缺少飞书 profile，暂时无法生成飞书文档")
    raw_title = " ".join(str(title or "").split())
    clean_title = (raw_title[:99] + "…" if len(raw_title) > 100 else raw_title) or f"Covey 对话分享 · {time.strftime('%m-%d %H:%M')}"
    body = str(markdown or "").strip()
    if not body:
        raise ValueError("分享内容为空，无法生成飞书文档")

    folder = _share_folder(state_dir, profile, owner_id, folder_name, log)
    with private_folder(state_dir, STATE + "/share-staging") as staging:
        name = "share.md"
        write_private_text(staging / name, card_markdown(body))
        imported = drive_call(profile, "+import", "--file", name, "--type", "docx", "--name", clean_title,
                              "--folder-token", folder, cwd=staging, timeout=IMPORT_SECONDS, log=log)
    url = str(imported.get("url") or "").strip()
    token = str(imported.get("token") or "").strip()
    if not url or not token:
        raise ValueError("飞书云文档导入未返回链接，请稍后重试")
    return {"url": url, "token": token, "title": clean_title}
