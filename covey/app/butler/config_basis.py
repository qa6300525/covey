"""Why a topic the butler or a project's lead opens, or a batch of topics it switches, names a Harness, model or budget
(T786): the owner's words, not a preference stretched past the kind of work it was said for.

A model's call of topic_start or project_topic_start (``CHECKED``, refused by app/butler/butler_tools.py before it runs) that names
``harness``, ``model`` or ``effort``, and every call of topics_switch (app/butler/batch_switch.py), gives ``basis``: a run of the owner's own words of the turn (app/butler/butler_handoff.py
``asked``: the message the turn answers and the supplements it took), a run of a principle's text, of a rule or a decision of
the owner's (core/memstore.py) or of a line of the lead's project memory, or the short code of a memory entry
(core/memstore.py CODE_RE, ``R7K2M``: one the owner said that holds, or one the turn carried), the id of a principle
(core/principles.py, ``p1a2b3c``, also as an alias of the entry it became) or of a memory line the turn carried (``M12``,
its job record's ``memory_ids``, app/memory/memory_turn.py). ``check`` finds it or says why not; the caller refuses the call then, so
the model leaves the fields empty (the settings' default) or asks. What it found (``shown``) is kept with the plan and said
where the owner sees the configuration: the topic card's line (按「…」) and the batch switch card.

Words are compared without spaces, punctuation and case (``compact``): "用 Codex" is "用codex". A quote shorter than
``SHORTEST`` characters so compared is never a basis (a bare "codex" could come from anywhere).
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from covey.app.butler.butler_env import arg_text

FIELDS = ("harness", "model", "effort")
# The model's calls app/butler/butler_tools.py checks before they run (ButlerTools.refusal): topics_switch checks its own.
CHECKED = frozenset({"topic_start", "project_topic_start"})
SHORTEST = 3  # Characters of a quote, compacted.
SHOWN = 24  # Characters of what the cards say of a basis.
PRINCIPLE_ID = re.compile(r"\bp[0-9a-f]{6}\b")
MEMORY_ID = re.compile(r"\bM\d{2,3}\b")
CODE = re.compile(r"(?<![0-9A-Za-z])[RDN][0-9A-HJKMNP-TV-Z]{4,6}(?![0-9A-Za-z])")  # core/memstore.py CODE_RE, in a run of words.
QUOTES = "「」『』“”\"'‘’《》"
MISSING = ("填了 harness、model 或 effort 就要写 basis：用户这一轮原话里连续的一段，或记忆的短码（R7K2M）、"
           "记下的原则编号（p1a2b3c）、这一轮带的记忆编号（M12）。用户没点名、原则也没明说这一类事用它时，不要填这几项，用设置里的默认。")
NOT_FOUND = ("basis「{basis}」在用户这一轮的原话、记下的原则和这一轮带的记忆里都没找到，没有执行。"
             "写用户原话里连续的一段或编号；原则或记忆只管它说的那类事（如“监视进程这类用 Codex”不管修代码），"
             "对不上就不要填 harness、model、effort，用设置里的默认。")


def named(args) -> bool:
    """Whether a call names a Harness, model or budget of its own."""
    return any(arg_text(args.get(field)) for field in FIELDS)


def compact(text) -> str:
    """``text`` lower-cased without spaces, punctuation and symbols: what a quote is compared by."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", str(text or "")).lower()
                   if not ch.isspace() and not unicodedata.category(ch).startswith(("P", "S")))


def short(text, limit=SHOWN) -> str:
    text = " ".join(str(text or "").split()).strip(QUOTES + " ")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _principles(state_dir):
    from covey.core import principles

    try:
        return principles.entries(state_dir)
    except (OSError, ValueError):
        return []


def _project_lines(state_dir, project_id):
    """The texts of the project's memory lines (core/project_memory.py, and its decisions of decisions.jsonl), for a lead's
    basis; () without a project."""
    if not project_id:
        return ()
    try:
        from covey.app.project.project_context import decision_rows
        from covey.core import project_memory, projects

        rows = project_memory.live(Path(state_dir), projects.read_record(Path(state_dir), project_id))
        rows += [row for row in decision_rows(Path(state_dir), project_id, rows) if not row["deleted"]]
    except Exception:  # noqa: BLE001 - only a basis the lead may quote; no project memory is none
        return ()
    return tuple(str(row.get("text") or "") for row in rows if isinstance(row, dict))


def _owner_texts(state_dir):
    """The texts of the owner's global rules and decisions (core/memstore.py), what a principle's text is now too; () when
    they cannot be read."""
    try:
        from covey.core import memstore

        return tuple(entry.text for entry in memstore.entries(Path(state_dir), scope="global", kinds=("rule", "decision"))
                     if entry.said == "owner")
    except Exception:  # noqa: BLE001 - no basis from them
        return ()


def _entry(state_dir, key):
    try:
        from covey.core import memstore

        return memstore.find(Path(state_dir), key)
    except Exception:  # noqa: BLE001 - no entry
        return None


def _owner_only_text(text: str) -> str:
    """Keep only the owner's own words from ``text``: strip relayed non-owner notes in question answers and drop
    attached materials (merged forwards, quoted messages, Bridge attachment blocks)."""
    from covey.app import answers
    from covey.app.butler import butler_handoff

    raw = str(text or "").strip()
    if not raw:
        return ""
    if raw.lstrip().startswith(answers.ANSWER_START):
        parts = answers.answer_parts(raw)
        if parts:
            kept = [body for kind, body in parts if kind in ("question", "answer", "note") and body]
            if kept:
                return "\n".join(kept)
    own, _ = butler_handoff.materials("", raw)
    return own.strip()


def _extract_handover_owner(text: str) -> str:
    """Extract only the owner's words from a handover prompt/message (WHOLE_HEAD or '你在 … 说：'), never the asking
    topic's summary ('转交说明'), background, or trailing notes."""
    from covey.app.butler import butler_asks

    raw = str(text or "").strip()
    if not raw:
        return ""
    extracted = butler_asks.handover_words(raw)
    if extracted == raw and raw.startswith("↪ ") and "转给管家" in raw.splitlines()[0]:
        return ""
    return _owner_only_text(extracted)


def _turn_owner_sources(state_dir, job_key, project_id="") -> list[str]:
    """Complete verified owner words carried by ``job_key`` (and its retry / owner-answered continuation chain):
    covers direct messages, full handover text (not only the 200-char display summary), question-card supplements,
    butler-relayed quotes on lead turns, and member-topic requests taken by a project lead. Never includes agent-written
    handover notes, relayed non-owner notes, or attached materials."""
    from covey.app.butler import butler_asks, butler_handoff
    from covey.core import projects, turn_source
    from covey.core.jobs import find_job_record
    from covey.core.state import read_object

    state = Path(state_dir)
    _, _, chain = butler_asks.handover_chain(state, job_key)
    if not chain:
        owner = butler_handoff.asked(state, job_key)
        return [owner.words] if owner.words else []
    sources: list[str] = []

    def add(value: str) -> None:
        cleaned = str(value or "").strip()
        if cleaned and cleaned not in sources:
            sources.append(cleaned)

    for key, rec in chain:
        is_handover = turn_source.kind(rec) == turn_source.HANDOVER
        owner = butler_handoff.asked(state, key)
        said_items = getattr(owner, "said", None)
        if not said_items:
            raw_words = str(getattr(owner, "words", "") or "")
            if raw_words:
                if is_handover or (raw_words.startswith("↪ ") and "转给管家" in raw_words.splitlines()[0]):
                    add(_extract_handover_owner(raw_words))
                else:
                    add(_owner_only_text(raw_words))
        else:
            raw_full = getattr(owner, "full", ()) or ()
            fulls = raw_full if len(raw_full) == len(said_items) else tuple(w for w, _ in said_items)
            for (words, _), full in zip(said_items, fulls):
                if is_handover or (words.startswith("↪ ") and "转给管家" in words.splitlines()[0]):
                    add(_extract_handover_owner(full))
                    add(_extract_handover_owner(words))
                else:
                    if words.startswith(butler_handoff.NOTE) or full.startswith(butler_handoff.NOTE):
                        add(_owner_only_text(butler_handoff.quoted_words(full or words)))
                    else:
                        add(_owner_only_text(words))
                        if full and full != words:
                            own, _ = butler_handoff.materials(words, full)
                            add(_owner_only_text(own))
        if is_handover:
            handoff = rec.get("handoff") if isinstance(rec.get("handoff"), dict) else {}
            add(_owner_only_text(str(handoff.get("origin_text") or "")))
            origin = turn_source.origin(rec)
            orig_topic, orig_mid = origin.get("topic", ""), origin.get("message_id", "")
            asker = find_job_record(state, orig_mid) if orig_topic and orig_mid else None
            ask_key = str((asker or {}).get("key") or "")
            if ask_key:
                saved = read_object(butler_asks.record_path(state, ask_key))
                add(_owner_only_text(str(saved.get("owner_words") or "")))
                add(_owner_only_text(butler_asks.owner_words(state, orig_topic, orig_mid, ask_key)))
        if project_id:
            for item in butler_asks.taken_member_asks(state, project_id, key):
                ask_rec = item["ask"]
                receipt = item["receipt"]
                add(_owner_only_text(str(ask_rec.get("owner_words") or "")))
                full_file = str(ask_rec.get("full_text_file") or "")
                if not full_file:
                    full_file = str(receipt.get("full_text_file") or "")
                if full_file:
                    content = projects.read_full_text_file(full_file)
                    if content:
                        add(_owner_only_text(content))
                topic_id = str(receipt.get("thread") or "")
                mid = str(receipt.get("message_id") or "")
                if topic_id and mid and item["ask_key"]:
                    add(_owner_only_text(butler_asks.owner_words(state, topic_id, mid, item["ask_key"])))
    return sources


def check(state_dir, job_key, basis, *, project_id="") -> tuple[str, str]:
    """(what the cards say of ``basis``, '') when it is found as the module says; ('', why not) otherwise."""
    from covey.core.jobs import find_job_record

    basis = arg_text(basis, 300)
    if not basis:
        return "", MISSING
    rows = _principles(state_dir)
    for pid in PRINCIPLE_ID.findall(basis):
        row = next((row for row in rows if row.get("id") == pid), None)
        if row is not None:
            return short(row.get("text")), ""
        entry = _entry(state_dir, pid)  # A principle moved into the memory: its old id is the entry's alias.
        if entry is not None and entry.status == "active":
            return short(entry.text), ""
    record = find_job_record(Path(state_dir), str(job_key or "")) or {}
    carried = {str(row.get("n")) for row in record.get("memory_ids") or () if isinstance(row, dict)}
    refs = {str(row.get("ref")) for row in record.get("memory_ids") or () if isinstance(row, dict) and row.get("ref")}
    for number in MEMORY_ID.findall(basis):
        if number in carried:
            return f"记忆 {number}", ""
    for code in CODE.findall(basis):
        entry = _entry(state_dir, code)
        if entry is not None and entry.status == "active" and (
                (entry.said == "owner" and entry.kind in ("rule", "decision")) or entry.ref in refs
                or any(alias in refs for alias in entry.aliases)):
            return short(entry.title or entry.text), ""
    wanted = compact(re.sub(PRINCIPLE_ID.pattern + "|" + MEMORY_ID.pattern, "", basis))  # A code-like word may be a quote's.
    if len(wanted) >= SHORTEST:
        sources = [*_turn_owner_sources(state_dir, job_key, project_id=project_id),
                   *(str(row.get("text") or "") for row in rows), *_owner_texts(state_dir),
                   *_project_lines(state_dir, project_id)]
        if any(wanted in compact(source) for source in sources if source):
            return short(basis), ""
    return "", NOT_FOUND.format(basis=short(basis, 60))


def line(shown) -> str:
    """The part of a configuration line that says what picked it: 按「…」; '' without a basis."""
    return f"按「{shown}」" if shown else ""
