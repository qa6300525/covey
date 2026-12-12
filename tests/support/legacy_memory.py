"""Memory files as releases before the memory store (core/memstore.py) wrote them, for the tests of what this release
reads from them: an answered question as a line of a project's memory.json (``note_answers``), the old use counts of
memory-usage.json (``noted``) and a principle's new words in principles.json (``edit_principle``). No writer of this
release makes them any more; they were core/project_memory.py note_answers, core/memory_usage.py note and
core/principles.py edit, word for word but for what the tests never asked of them."""
from __future__ import annotations

import time

from covey.core import memory_usage, principles, project_memory
from covey.core.locks import shared_file_lock
from covey.core.state import utc_now_iso, write_json


def note_answers(state_dir, project_id, record, lines, *, now=None) -> list:
    """The owner's answers to one question card: the question record ``record`` kept whole in answers/<token>.json the
    first time, and each of ``lines`` ({index, item, text, valid?}) an entry of its own, a decision of ``owner_answer``
    whose id is ``answer_id``, its origin in the meta; one with ``valid`` (``SETTLED``) history from the start. An answer
    that is there already, or that the owner deleted, is not noted again. [(the entry, whether it is new)], one a line."""
    pm = project_memory
    stamp = time.time() if now is None else now
    token = str(record.get("token") or "")
    path = pm.answer_path(state_dir, project_id, token)
    kept = {key: record[key] for key in ("token", "topic_id", "job_id", "job_key", "questions", "answers", "supplement",
                                         "attachments", "created_at") if key in record}
    job = str(record.get("job_key") or record.get("job_id") or "")

    def edit(rows, meta):
        if not path.exists():
            write_json(path, {"schema_version": pm.SCHEMA, **kept, "noted_at": stamp}, ensure_ascii=False, indent=1)
        out = []
        for line in lines:
            entry_id = pm.answer_id(token, line["index"])
            same = next((row for row in rows if row["id"] == entry_id), None)
            if same is not None:
                out.append((same, False))
                continue
            origin = pm._origin({"question": token, "item": str(line.get("item") or ""), "index": line["index"],
                                 "topic": str(record.get("topic_id") or ""), "job": job})
            entry = {"id": entry_id, "text": pm.clean(line["text"], pm.ANSWER_TEXT), "kind": "decision",
                     "source": "owner_answer", "at": stamp, "deleted": 0}
            settled = {"valid": line["valid"]} if line.get("valid") in pm.SETTLED else {}
            if entry["text"]:
                rows.append(entry)
                meta[entry_id] = {"origin": origin, **settled}
                out.append(({**entry, "origin": origin, **settled}, True))
        return out
    return pm._edit(state_dir, project_id, edit, None, stamp)


def noted(state_dir, refs, *, now=None) -> int:
    """``refs`` used by one turn in memory-usage.json: each one's count up by one, its ``last`` now."""
    refs = list(dict.fromkeys(str(ref) for ref in refs or () if ref))
    if not refs:
        return 0
    stamp = time.time() if now is None else now
    with shared_file_lock(memory_usage.path(state_dir)):
        found = memory_usage.read(state_dir)
        for ref in refs:
            row = found.get(ref) or {"n": 0, "last": 0.0}
            found[ref] = {"n": row["n"] + 1, "last": stamp}
        write_json(memory_usage.path(state_dir), {"schema_version": 1, "refs": found}, ensure_ascii=False)
    return len(refs)


def edit_principle(state_dir, pid, text, *, now=None) -> dict | None:
    """New words for the principle ``pid`` in principles.json (its id, group, 常驻 and ``at`` stay; ``edited`` is now): it,
    with its "scope" and "workspace"; None when there is none."""
    text = principles.clean_text(text)
    with shared_file_lock(principles.path(state_dir)):
        data, bad = principles._read(state_dir, writing=True)
        groups = [(principles.OWNER, "", data["owner"]),
                  *((principles.WORKSPACE, name, group) for name, group in data["workspaces"].items())]
        for scope, name, group in groups:
            for item in group:
                if item["id"] != pid:
                    continue
                if item["text"] != text:
                    item["text"], item["edited"] = text, utc_now_iso()
                    principles._write(state_dir, data, bad, time.time() if now is None else now)
                return {"scope": scope, "workspace": name, **item}
    return None
