"""全文文档: a long reply's whole text in a Feishu cloud document, its card keeping only the conclusion, what it asks the
owner and a line that opens the document (docs/usage.md 全文文档), as the owner chose on the web
page's 设置: 长回答 (core/butler_settings.py ``reply_doc``).

At 整段显示在卡片上 (``card``, the default) every card is as it was: the reply whole on it (docs/ui.md U10). At 超过 3000 字转成云文档
(``doc``), a reply over CHARS characters (``long``), or one of at least TABLE_CHARS with two tables or a table of WIDE columns
or more, is imported once as a document (``document``: `lark-cli drive +import --type docx`, as the bot) into a folder of
the day under a root folder of the bot's cloud space shared with the owner; a group's document is shared with the group
too, read only. Its card shows ``brief`` of the reply and the document's line (``shown``); 这一轮中途的汇报 stays under it
as it was. Each document is kept by the digest of the reply's words (``<state>/reply-docs/<digest>.json``), so the
topic's answer card, its relay at the private chat's top level and every redelivery link the same one.

``shown`` never raises: a step that fails (the app may not import documents, the owner is not known yet) is one log line
and the reply whole on its card, as off. It calls Feishu, so never under a record's lock (rule 1)."""
from __future__ import annotations

import hashlib
import re
import time

from covey.core import rich_md
from covey.core import butler_settings
from covey.core.groups import read_group
from covey.core.rich_md import card_markdown
from covey.core.state import private_folder, private_staging, read_for_write, read_object, write_json, write_private_text

CHARS = 3000  # A reply over this many characters, spaces left out, goes to a document (the row's words say it).
TABLE_CHARS = 800  # A shorter reply stays on its card whatever its tables.
WIDE = 5  # A table of this many columns or more reads badly on a card.
SHORT = 16  # An opening of fewer characters (a heading, "结论：") takes the next part in too.
OPENING = 600  # An opening longer than this is cut after its paragraphs (a reply with no headings).
FOLDER = "Covey 全文文档"
DAYS_KEPT = 7  # Day folders folder.json remembers.
STATE = "reply-docs"
IMPORT_SECONDS = 90
# A part that asks the owner something goes on the card too, wherever it is in the reply.
ASKS = re.compile(r"待你?确认|待你?定|要你定|要你决定|需要你|待定项|待决定|你来定|请你?确认|待回答")
_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^#{1,6}\s+\S")
_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def threshold(state_dir) -> int:
    """The characters a reply must pass to go to a document: CHARS while 长回答 says 转成云文档, else 0 (a settings file
    that cannot be read too: the reply goes whole, as it always did)."""
    try:
        return CHARS if butler_settings.load(state_dir).reply_doc == "doc" else 0
    except Exception:  # noqa: BLE001 - as at the default
        return 0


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


def tables(text) -> list:
    """The columns of each table of ``text``, code blocks left out."""
    return [line.strip().strip("|").count("|") + 1 for line, fenced in _lines(text) if not fenced and _RULE.match(line)]


def long(text, chars) -> bool:
    """Whether ``text`` goes to a document under a threshold of ``chars`` (0: never)."""
    if not chars:
        return False
    n = size(text)
    if n > chars:
        return True
    found = tables(text)
    return n >= TABLE_CHARS and (len(found) >= 2 or any(columns >= WIDE for columns in found))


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
    """What the card of a reply that went to a document says of it: its opening part (the next one too when the opening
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


def doc_line(text, url, group) -> str:
    """The card's line that opens the document of ``text``: how long it is, its parts and tables, who can read it."""
    n = size(text)
    count = f"{round(n, -2):,}" if n >= 1000 else str(n)
    sections = sum(1 for heading, _ in parts(text) if heading)
    facts = [f"约 {count} 字", *([f"{sections} 节"] if sections else []),
             *([f"{len(tables(text))} 张表"] if tables(text) else []), "本群成员可看" if group else "只有你能看"]
    return f"**全文在云文档** <font color='grey'>{' · '.join(facts)}</font>　[打开全文]({url})"


def digest(text) -> str:
    return hashlib.sha256(" ".join(str(text or "").split()).encode("utf-8")).hexdigest()


def _owner(state_dir) -> tuple:
    """(owner's open_id, the owner's private chat) as owner-chat.json names them; '' for each it does not."""
    saved = read_object(state_dir / "owner-chat.json")
    return str(saved.get("owner") or ""), str(saved.get("chat_id") or "")


def _folder(state_dir, profile, owner, log) -> str:
    """Today's folder under the root folder (FOLDER, shared with ``owner``), each made when missing."""
    from covey.feishu.drive import drive_call

    path = private_staging(state_dir, STATE) / "folder.json"
    saved = read_for_write(path)
    if not saved.get("root"):
        data = drive_call(profile, "+create-folder", "--name", FOLDER, log=log)
        saved = {"root": data["folder_token"], "url": data.get("url", ""), "days": {}}
        write_json(path, saved, ensure_ascii=False)
    if saved.get("owner") != owner:
        drive_call(profile, "+member-add", "--token", saved["root"], "--type", "folder", "--member-type", "openid",
                   "--member-id", owner, "--perm", "full_access", "--yes", log=log)
        saved["owner"] = owner
        write_json(path, saved, ensure_ascii=False)
    today = time.strftime("%Y-%m-%d", time.localtime())
    days = dict(saved.get("days") or {})
    if not days.get(today):
        data = drive_call(profile, "+create-folder", "--name", today, "--folder-token", saved["root"], log=log)
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - DAYS_KEPT * 86400))
        days = {day: token for day, token in days.items() if day >= since}
        days[today] = data["folder_token"]
        saved["days"] = days
        write_json(path, saved, ensure_ascii=False)
    return days[today]


def document(state_dir, profile, text, *, chat_id, title, log, owner=("", "")) -> tuple:
    """(url, whether the chat ``chat_id`` is a group it is shared with) of the document of ``text``: the one made
    before for the same words, else imported now (``title`` its name); a group's chat is added read only the first
    time its card links it. ``owner``: (the owner's open_id, the owner's private chat), ``_owner``. ('', False) when
    it cannot be: unknown owner, an import or a share that failed."""
    from covey.feishu.drive import drive_call

    owner, private = owner
    if not owner or not profile:
        log("reply document skipped: " + ("owner unknown" if not owner else "no profile"))
        return "", False
    group = bool(chat_id) and chat_id != private and bool(read_group(state_dir, chat_id))
    path = private_staging(state_dir, STATE) / f"{digest(text)}.json"
    saved = read_for_write(path)  # Two sends of the same words at once may each import one; the later is kept.
    if not saved.get("url"):
        folder = _folder(state_dir, profile, owner, log)
        with private_folder(state_dir, STATE + "/staging") as staging:
            name = "reply.md"
            write_private_text(staging / name, card_markdown(text))
            data = drive_call(profile, "+import", "--file", name, "--type", "docx", "--name", title, "--folder-token",
                              folder, cwd=staging, timeout=IMPORT_SECONDS, log=log)
        if not data.get("url") or not data.get("token"):
            log("reply document import gave no url")
            return "", False
        saved = {"url": data["url"], "token": data["token"], "chats": [], "made_at": int(time.time())}
        write_json(path, saved, ensure_ascii=False)
    if group and chat_id not in (saved.get("chats") or []):
        drive_call(profile, "+member-add", "--token", saved["token"], "--type", "docx", "--member-type", "openchat",
                   "--member-id", chat_id, "--perm", "view", "--yes", log=log)
        saved = {**saved, "chats": [*(saved.get("chats") or []), chat_id]}
        write_json(path, saved, ensure_ascii=False)
    return saved["url"], group


def shown(state_dir, profile, text, *, chat_id="", title="", log=None) -> str:
    """``text`` as its card shows it: with 长回答 at 转成云文档 and the reply ``long``, ``brief`` of it and the line of its
    document (这一轮中途的汇报 after them as before); else, or when the document cannot be had, ``text`` itself."""
    from covey.cards.review import split_stages
    from covey.core.trace import STAGE_HEADING

    chars = threshold(state_dir)
    if not chars:  # Whole on the card: nothing else is read or called.
        return text
    log = log or (lambda _line: None)
    text = str(text or "")
    main, stages = split_stages(text)
    if not long(main, chars):
        return text
    try:
        url, group = document(state_dir, profile, rich_md.ui_summaries(rich_md.figure_captions(main)), chat_id=chat_id,
                              title=title or "全文", log=log, owner=_owner(state_dir))  # A document draws no figure or ui block.
    except Exception as exc:  # noqa: BLE001 - the reply whole on its card, as off
        log(f"reply document failed: {type(exc).__name__}: {str(exc)[:200]}")
        return text
    if not url:
        return text
    card = "\n\n".join(piece for piece in (brief(main), doc_line(main, url, group)) if piece)
    return card + (f"\n\n---\n{STAGE_HEADING}\n{stages}" if stages else "")


def title_of(label, text) -> str:
    """A document's name: the topic's label and the reply's first words, then the time."""
    from covey.cards.review import answer_lead

    lead = answer_lead(text, 30)
    return " · ".join(piece for piece in (str(label or "").strip(), lead, time.strftime("%m-%d %H:%M")) if piece)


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

    owner_id = str((owner[0] if owner else "") or _owner(state_dir)[0] or "")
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
