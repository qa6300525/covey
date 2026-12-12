"""The avatars of the private chat's cards (docs/ui.md 5.3): which picture a speaker has, and the image keys Feishu gave them.

The pictures are in covey/assets/avatars/: ``butler.png`` for the butler (replace the file to change it) and ``POOL``
for the project leads; a topic has no picture, its T number is its badge (cards/ui.py topic_badge). A lead's picture is picked once from its project id and kept in
``<state>/avatars.json`` (``leads``: {chat: {project id: name}}, optional ``manual``: {chat: [project id, ...]}): the id's stable hash picks one from ``POOL``, a name another
project of the same chat has is passed over for the next free one, a project that no longer exists frees its name. When two live (active/paused) projects share a picture and
the later or reopened one was not manually assigned via ``set_lead_name``, it automatically re-picks an active-unused (or strictly less-used) picture and refreshes the file.
The same file holds the image keys (``keys``: {profile: {sha256 of the file: image_key}}), so a picture uploaded once is
used again, and one whose file changed is uploaded again (feishu/avatars.py). Nothing here does network."""
from __future__ import annotations

import hashlib
from pathlib import Path

from covey.core import file_cache, projects
from covey.core.locks import shared_file_lock
from covey.core.state import read_for_write, read_object, write_json

BUTLER = "butler"
# Modern geometric bots (8), retained high-saturation DiceBear Moods (4) & sea set (3), and stylized memes (64):
# filenames without ".png".
POOL = (
    "bot-cobalt", "bot-coral", "bot-emerald", "bot-amber",
    "bot-violet", "bot-saturn", "bot-teal", "bot-berry",
    "G-1", "G-3", "G-7", "G-9",
    "sea-octopus", "sea-puffer", "sea-sponge",
    "meme-chill-guy", "meme-this-is-fine", "meme-stonks", "meme-red-pepe",
    "meme-malou", "meme-suanniao", "meme-cheems", "meme-cry-thumb",
    "meme-huh-cat", "meme-panda-sweat", "meme-subway-phone", "meme-polite-cat",
    "meme-doge", "meme-capybara", "meme-sweat-bean", "meme-huaji",
    "meme-nick-q", "meme-harold", "meme-smudge-cat", "meme-bongo-cat",
    "meme-khaby", "meme-marmot", "meme-shushu", "meme-wooden-fish",
    "meme-eat-melon", "meme-salted-fish", "meme-table-flip", "meme-deal-with-it",
    "meme-loading-cat", "meme-zundu-cat", "meme-touch-fish", "meme-zhenxiang",
    "meme-banana-cat", "meme-happy-cat", "meme-pop-cat", "meme-side-eye-dog",
    "meme-bonk-shiba", "meme-sad-hamster", "meme-scream-chicken", "meme-goose-knife",
    "meme-fire-chaos", "meme-cool-frog", "meme-coffee-iv", "meme-ddl-rush",
    "meme-code-works", "meme-cyber-incense", "meme-clock-out", "meme-meeting-daze",
    "meme-payday", "meme-night-owl", "meme-pass-pot", "meme-move-bricks",
    "meme-galaxy-brain", "meme-milk-tea", "meme-panda-point", "meme-smart-fox",
    "meme-hold-on", "meme-red-flower", "meme-clown", "meme-empty-wallet",
    "meme-shock-cat", "meme-zen-cat", "meme-lucky-koi", "meme-charge-duck",
)
LIVE_STATES = (projects.ACTIVE, projects.PAUSED)
ASSETS = Path(__file__).resolve().parents[1] / "assets" / "avatars"
FILE = "avatars.json"


def asset(name) -> Path | None:
    """The picture file of ``name`` (BUTLER or one of POOL); None for any other name or a missing file."""
    if name not in (BUTLER, *POOL):
        return None
    path = ASSETS / f"{name}.png"
    return path if path.is_file() else None


def digest(name) -> str:
    """The SHA-256 of ``name``'s picture file; '' without one."""
    path = asset(name)
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path else ""
    except OSError:
        return ""


def pick(project_id, taken=(), active_counts=None) -> str:
    """The name of POOL for ``project_id``: its hash's place, else the next one not in ``taken``. When every name in
    POOL has been taken (more historical projects than ``len(POOL)``) and ``active_counts`` ({name: count among
    active/paused projects}) is given, prefer an avatar unused by active projects, else the least-used active avatar in
    ring order."""
    start = int(hashlib.sha256(str(project_id).encode()).hexdigest(), 16) % len(POOL)
    ring = [POOL[(start + step) % len(POOL)] for step in range(len(POOL))]
    free = next((name for name in ring if name not in taken), None)
    if free is not None:
        return free
    if isinstance(active_counts, dict):
        unused_active = next((name for name in ring if active_counts.get(name, 0) == 0), None)
        if unused_active is not None:
            return unused_active
        return min(ring, key=lambda name: active_counts.get(name, 0))
    return POOL[start]


def _active_counts(state_dir, leads, exclude_pid=None) -> dict:
    """Counts of avatars currently used by ACTIVE/PAUSED projects in ``leads``."""
    counts = {}
    for pid, name in leads.items():
        if pid == exclude_pid or name not in POOL:
            continue
        rec = projects.read_record(state_dir, pid)
        if rec and projects.state_of(rec) in LIVE_STATES:
            counts[name] = counts.get(name, 0) + 1
    return counts


def _manual_map(data) -> dict[str, list[str]]:
    """Normalized ``manual`` map ({chat_id: [project_id, ...]}), compatible with legacy files lacking the field."""
    raw = data.get("manual")
    if not isinstance(raw, dict):
        return {}
    result: dict[str, list[str]] = {}
    for chat, items in raw.items():
        if not isinstance(chat, str) or not isinstance(items, list):
            continue
        seen: list[str] = []
        for pid in items:
            if isinstance(pid, str) and pid and pid not in seen:
                seen.append(pid)
        if seen:
            result[chat] = seen
    return result


def _clean_leads(state_dir, leads: dict, exclude_pid: str) -> dict[str, str]:
    """Keep valid avatar entries for projects other than ``exclude_pid`` whose records still exist on disk."""
    return {
        pid: pic for pid, pic in leads.items()
        if pic in POOL and pid != exclude_pid and projects.read_record(state_dir, pid)
    }


def _prune_manual(manual_chats: dict[str, list[str]], chat_id: str, kept_leads: dict[str, str]) -> None:
    """Drop removed projects from ``manual_chats[chat_id]`` so stale ids do not linger."""
    kept = [pid for pid in manual_chats.get(chat_id, ()) if pid in kept_leads]
    if kept:
        manual_chats[chat_id] = kept
    else:
        manual_chats.pop(chat_id, None)


def _write_ledger(path: Path, data: dict, chats: dict, chat_id: str, leads: dict, manual_chats: dict) -> None:
    """Persist ``leads`` and optional ``manual`` back to ``avatars.json`` while preserving unrelated keys."""
    updated = {**data, "leads": {**chats, chat_id: leads}}
    if manual_chats:
        updated["manual"] = manual_chats
    else:
        updated.pop("manual", None)
    write_json(path, updated, ensure_ascii=False, indent=1)


def _active_since(record: dict, project_id: str) -> tuple[float, str]:
    """Deterministic seniority key for live-avatar tie-breaking: earlier active holder keeps its picture."""
    since = 0.0
    for field in ("created_at", "activated_at"):
        raw = record.get(field)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw) > since:
            since = float(raw)
    reopened = record.get("reopened")
    if isinstance(reopened, list):
        for row in reopened:
            at = row.get("at") if isinstance(row, dict) else None
            if isinstance(at, (int, float)) and not isinstance(at, bool) and float(at) > since:
                since = float(at)
    undo = record.get("undo")
    used = undo.get("used_at") if isinstance(undo, dict) else None
    if isinstance(used, (int, float)) and not isinstance(used, bool) and float(used) > since:
        since = float(used)
    return since, project_id


def _needs_rebalance(state_dir, leads: dict, project_id: str, current: str, prefer_yield: bool) -> bool:
    """Whether live project ``project_id`` shares ``current`` with an earlier (or, on reopen, any) live peer."""
    peers = [pid for pid, pic in leads.items() if pid != project_id and pic == current]
    if not peers:
        return False
    own = projects.read_record(state_dir, project_id, readonly=True)
    if not own or projects.state_of(own) not in LIVE_STATES:
        return False
    own_key = _active_since(own, project_id)
    for peer_id in peers:
        peer = projects.read_record(state_dir, peer_id, readonly=True)
        if not peer or projects.state_of(peer) not in LIVE_STATES:
            continue
        if prefer_yield or _active_since(peer, peer_id) < own_key:
            return True
    return False


def _resolve_lead(state_dir, chat_id, project_id, *, create: bool, prefer_yield: bool) -> str:
    if not state_dir or not chat_id or not project_id:
        return ""
    path = Path(state_dir) / FILE
    # Fast lock-free read path: avoid cross-process avatars.json.lock on steady-state lookups.
    cached = file_cache.read_object_cached(path, copy_result=False)
    if cached:
        chats = cached.get("leads") if isinstance(cached.get("leads"), dict) else {}
        leads = chats.get(chat_id) if isinstance(chats.get(chat_id), dict) else {}
        current = leads.get(project_id)
        if current in POOL:
            manual_raw = cached.get("manual")
            chat_manual = manual_raw.get(chat_id) if isinstance(manual_raw, dict) else None
            is_manual = isinstance(chat_manual, list) and project_id in chat_manual
            if is_manual or not _needs_rebalance(state_dir, leads, project_id, current, prefer_yield):
                return current
        elif not create and file_cache.active() is None:
            return ""
    elif not create and not path.is_file():
        return ""
    try:
        with shared_file_lock(path):
            # Re-read from disk under lock (bypassing file_cache) and double-check to prevent concurrent races.
            data = read_for_write(path)
            chats = data["leads"] if isinstance(data.get("leads"), dict) else {}
            leads = chats.get(chat_id) if isinstance(chats.get(chat_id), dict) else {}
            manual_chats = _manual_map(data)
            manual_set = set(manual_chats.get(chat_id, ()))
            current = leads.get(project_id)
            if current in POOL:
                if project_id in manual_set or not _needs_rebalance(state_dir, leads, project_id, current, prefer_yield):
                    return current
                cleaned = _clean_leads(state_dir, leads, project_id)
                active_counts = _active_counts(state_dir, cleaned, project_id)
                candidate = pick(project_id, set(cleaned.values()), active_counts=active_counts)
                if candidate == current or active_counts.get(candidate, 0) >= active_counts.get(current, 0):
                    return current
                cleaned[project_id] = candidate
                _prune_manual(manual_chats, chat_id, cleaned)
                _write_ledger(path, data, chats, chat_id, cleaned, manual_chats)
                return candidate
            if not create:
                return ""
            # A project that is gone (no record) lets go of its picture. Prune manual before inserting the
            # auto-assigned/migrated project so an automatically migrated avatar is not marked manually chosen.
            cleaned = _clean_leads(state_dir, leads, project_id)
            _prune_manual(manual_chats, chat_id, cleaned)
            active_counts = _active_counts(state_dir, cleaned, project_id)
            name = pick(project_id, set(cleaned.values()), active_counts=active_counts)
            cleaned[project_id] = name
            _write_ledger(path, data, chats, chat_id, cleaned, manual_chats)
            return name
    except OSError:
        return ""


def lead_name(state_dir, chat_id, project_id) -> str:
    """The name of the picture the lead of ``project_id`` has in ``chat_id`` (``pick`` the first time, then the one
    kept in <state>/avatars.json, healing live collisions for non-manual projects); '' when it cannot be kept."""
    return _resolve_lead(state_dir, chat_id, project_id, create=True, prefer_yield=False)


def reopen_lead(state_dir, chat_id, project_id) -> str:
    """Re-check a reopened project's cached avatar and yield if another live project already uses it."""
    return _resolve_lead(state_dir, chat_id, project_id, create=False, prefer_yield=True)


def set_lead_name(state_dir, chat_id, project_id, name) -> tuple[bool, str]:
    """Manually assign a picture from ``POOL`` to ``project_id`` in ``chat_id`` (v66); returns ``(changed, name)``."""
    if name not in POOL:
        raise ValueError("这个头像不在候选里")
    if not state_dir or not chat_id or not project_id:
        raise ValueError("缺少专项或会话信息")
    path = Path(state_dir) / FILE
    with shared_file_lock(path):
        data = read_for_write(path)
        chats = data["leads"] if isinstance(data.get("leads"), dict) else {}
        leads = chats.get(chat_id) if isinstance(chats.get(chat_id), dict) else {}
        manual_chats = _manual_map(data)
        chat_manual = list(manual_chats.get(chat_id, ()))
        same_pic = leads.get(project_id) == name
        if same_pic and project_id in chat_manual:
            return False, name
        cleaned = _clean_leads(state_dir, leads, project_id)
        cleaned[project_id] = name
        if project_id not in chat_manual:
            chat_manual.append(project_id)
        manual_chats[chat_id] = chat_manual
        _prune_manual(manual_chats, chat_id, cleaned)
        _write_ledger(path, data, chats, chat_id, cleaned, manual_chats)
        return (not same_pic), name


def cached_key(state_dir, profile, name) -> str:
    """The image key Feishu gave ``profile`` for the current file of ``name``; '' when there is none."""
    found = digest(name)
    keys = read_object(Path(state_dir) / FILE).get("keys") if state_dir else None
    per = keys.get(str(profile or "")) if isinstance(keys, dict) else None
    key = per.get(found) if found and isinstance(per, dict) else ""
    return key if isinstance(key, str) else ""


def remember_key(state_dir, profile, name, key) -> None:
    """Keep ``key`` as the image key of the current file of ``name`` for ``profile``. Never raises."""
    found = digest(name)
    if not state_dir or not found or not key:
        return
    path = Path(state_dir) / FILE
    try:
        with shared_file_lock(path):
            data = read_object(path)
            keys = data["keys"] if isinstance(data.get("keys"), dict) else {}
            per = keys.get(str(profile or "")) if isinstance(keys.get(str(profile or "")), dict) else {}
            write_json(path, {**data, "keys": {**keys, str(profile or ""): {**per, found: key}}},
                       ensure_ascii=False, indent=1)
    except OSError:
        pass
