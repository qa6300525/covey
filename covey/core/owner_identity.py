"""Logical owner identity and primary space, backwards-compatible with legacy Feishu files.

Persists ``<state>/owner-identity.json`` for Feishu-free deployments and multi-channel actor binding,
while deriving an in-memory identity from legacy ``bot-identity.json`` and ``owner-chat.json`` without
rewriting existing deployments on disk. Standard library and ``covey.core`` only.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from covey.core.channel_ids import (
    CHAT_ID,
    FEISHU,
    LOCAL_OWNER_ACTOR,
    WEB,
    WEB_OWNER_SPACE,
    is_feishu_open_id,
    normalize_slug,
    parse_channel,
)
from covey.core.locks import resource_lock
from covey.core.state import read_object, update_json

FILE_NAME = "owner-identity.json"
BOT_IDENTITY_FILE = "bot-identity.json"
OWNER_CHAT_FILE = "owner-chat.json"
SCHEMA_VERSION = 1


def _valid_actor(value: Any) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 128 or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    return text


def _valid_space(value: Any) -> str:
    text = str(value or "").strip()
    return text if CHAT_ID.fullmatch(text) else ""


@dataclass(frozen=True)
class OwnerIdentity:
    """Logical owner identity anchored to one primary workspace and optional per-channel bindings."""

    owner_id: str
    primary_space: str
    channel_actors: tuple[tuple[str, tuple[str, ...]], ...] = ()
    channel_chats: tuple[tuple[str, str], ...] = ()
    schema_version: int = SCHEMA_VERSION

    def actors_for(self, channel: str) -> tuple[str, ...]:
        """Actor IDs bound to ``channel``."""
        target = str(channel or "").strip().lower()
        for name, actors in self.channel_actors:
            if name == target:
                return actors
        return ()

    def all_actors(self) -> frozenset[str]:
        """Every actor ID that represents the owner across all bound channels."""
        out = {self.owner_id} if self.owner_id else set()
        for _channel, actors in self.channel_actors:
            out.update(actors)
        return frozenset(out)

    def chat_for(self, channel: str) -> str:
        """Bound owner private chat ID for ``channel``, or '' if unbound."""
        target = str(channel or "").strip().lower()
        for name, chat_id in self.channel_chats:
            if name == target:
                return chat_id
        return ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize to the on-disk JSON schema of ``owner-identity.json``."""
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "owner_id": self.owner_id,
            "primary_space": self.primary_space,
            "channel_actors": {channel: list(actors) for channel, actors in self.channel_actors if actors},
        }
        chats = {channel: chat_id for channel, chat_id in self.channel_chats if chat_id}
        if chats:
            data["channel_chats"] = chats
        return data


def identity_path(state_dir: str | Path) -> Path:
    """Path to ``<state>/owner-identity.json``."""
    return Path(state_dir) / FILE_NAME


def parse_identity(data: Any) -> OwnerIdentity | None:
    """Parse raw JSON data from ``owner-identity.json``, returning None when empty or malformed."""
    if not isinstance(data, dict):
        return None
    owner_id = _valid_actor(data.get("owner_id"))
    primary_space = _valid_space(data.get("primary_space"))
    if not owner_id or not primary_space:
        return None
    actors_raw = data.get("channel_actors")
    actors_pairs: list[tuple[str, tuple[str, ...]]] = []
    if isinstance(actors_raw, dict):
        for raw_ch, raw_list in sorted(actors_raw.items()):
            try:
                slug = normalize_slug(str(raw_ch))
            except ValueError:
                continue
            if not isinstance(raw_list, list):
                continue
            cleaned = tuple(dict.fromkeys(a for item in raw_list if (a := _valid_actor(item))))
            if cleaned:
                actors_pairs.append((slug, cleaned))
    chats_raw = data.get("channel_chats")
    chat_pairs: list[tuple[str, str]] = []
    if isinstance(chats_raw, dict):
        for raw_ch, raw_chat in sorted(chats_raw.items()):
            try:
                slug = normalize_slug(str(raw_ch))
            except ValueError:
                continue
            chat_id = _valid_space(raw_chat)
            if chat_id:
                chat_pairs.append((slug, chat_id))
    version = data.get("schema_version")
    schema_version = version if isinstance(version, int) and not isinstance(version, bool) and version >= 1 else SCHEMA_VERSION
    return OwnerIdentity(
        owner_id=owner_id,
        primary_space=primary_space,
        channel_actors=tuple(actors_pairs),
        channel_chats=tuple(chat_pairs),
        schema_version=schema_version,
    )


def derive_legacy(bot_data: Any, chat_data: Any) -> OwnerIdentity | None:
    """Derive an in-memory ``OwnerIdentity`` from legacy ``bot-identity.json`` and ``owner-chat.json``."""
    bot = bot_data if isinstance(bot_data, dict) else {}
    saved_chat = chat_data if isinstance(chat_data, dict) else {}
    owner = _valid_actor(bot.get("owner")) or _valid_actor(saved_chat.get("owner"))
    if not owner:
        return None
    chat_id = _valid_space(saved_chat.get("chat_id")) if saved_chat.get("owner") == owner else ""
    actors: tuple[tuple[str, tuple[str, ...]], ...] = ((FEISHU, (owner,)),) if is_feishu_open_id(owner) else ()
    chats: tuple[tuple[str, str], ...] = ((FEISHU, chat_id),) if chat_id and parse_channel(chat_id) != WEB else ()
    return OwnerIdentity(
        owner_id=owner,
        primary_space=chat_id,
        channel_actors=actors,
        channel_chats=chats,
    )


def read_identity(state_dir: str | Path | None) -> OwnerIdentity | None:
    """Read ``owner-identity.json`` or derive in-memory from legacy Feishu state without writing disk."""
    if state_dir is None:
        return None
    base = Path(state_dir)
    explicit = parse_identity(read_object(base / FILE_NAME))
    if explicit is not None:
        return explicit
    return derive_legacy(read_object(base / BOT_IDENTITY_FILE), read_object(base / OWNER_CHAT_FILE))


def owner_space_of(state_dir: str | Path | None) -> str:
    """Logical primary space recorded in ``state_dir`` (``owner-identity.json`` then ``owner-chat.json``), or ''."""
    if state_dir is None:
        return ""
    base = Path(state_dir)
    explicit = parse_identity(read_object(base / FILE_NAME))
    if explicit is not None:
        return explicit.primary_space
    chat_id = read_object(base / OWNER_CHAT_FILE).get("chat_id")
    return _valid_space(chat_id)


def ensure_local_identity(
    state_dir: str | Path,
    owner_id: str = LOCAL_OWNER_ACTOR,
    primary_space: str = WEB_OWNER_SPACE,
) -> OwnerIdentity:
    """Ensure a Feishu-free deployment has a concrete logical identity and primary space.

    Existing ``owner-identity.json`` or legacy ``bot-identity.json`` + ``owner-chat.json`` with a
    primary space are returned untouched without migrating legacy files.
    """
    base = Path(state_dir)
    existing = read_identity(base)
    if existing is not None and existing.primary_space:
        return existing
    target_owner = existing.owner_id if existing is not None else (_valid_actor(owner_id) or LOCAL_OWNER_ACTOR)
    target_space = _valid_space(primary_space) or WEB_OWNER_SPACE
    existing_actors = existing.channel_actors if existing is not None else ()
    existing_chats = existing.channel_chats if existing is not None else ()
    path = identity_path(base)
    with resource_lock("owner-identity", str(path)):
        def _init(current: dict[str, Any]) -> dict[str, Any]:
            parsed = parse_identity(current)
            if parsed is not None:
                return current
            return OwnerIdentity(
                owner_id=target_owner,
                primary_space=target_space,
                channel_actors=existing_actors,
                channel_chats=existing_chats,
            ).to_dict()

        saved = update_json(path, _init, ensure_ascii=False, indent=2)
    return parse_identity(saved) or OwnerIdentity(owner_id=target_owner, primary_space=target_space)


def bind_channel_actor(
    state_dir: str | Path,
    channel: str,
    actor_id: str,
    *,
    chat_id: str = "",
    default_owner_id: str = LOCAL_OWNER_ACTOR,
    default_space: str = WEB_OWNER_SPACE,
) -> OwnerIdentity:
    """Bind ``actor_id`` (and optional ``chat_id``) for ``channel`` in ``owner-identity.json``.

    Preserves the existing ``owner_id`` and ``primary_space`` so adding a channel never migrates topics.
    """
    slug = normalize_slug(channel)
    actor = _valid_actor(actor_id)
    if not actor:
        raise ValueError(f"invalid actor_id: {actor_id!r}")
    chat = _valid_space(chat_id) if chat_id else ""
    path = identity_path(state_dir)
    with resource_lock("owner-identity", str(path)):
        def _bind(current: dict[str, Any]) -> dict[str, Any]:
            parsed = parse_identity(current)
            if parsed is None:
                parsed = OwnerIdentity(
                    owner_id=_valid_actor(default_owner_id) or LOCAL_OWNER_ACTOR,
                    primary_space=_valid_space(default_space) or WEB_OWNER_SPACE,
                )
            actors_map: dict[str, list[str]] = {ch: list(vals) for ch, vals in parsed.channel_actors}
            ch_actors = actors_map.setdefault(slug, [])
            if actor not in ch_actors:
                ch_actors.append(actor)
            chats_map: dict[str, str] = dict(parsed.channel_chats)
            if chat:
                chats_map[slug] = chat
            updated = OwnerIdentity(
                owner_id=parsed.owner_id,
                primary_space=parsed.primary_space,
                channel_actors=tuple((ch, tuple(vals)) for ch, vals in sorted(actors_map.items()) if vals),
                channel_chats=tuple(sorted(chats_map.items())),
                schema_version=parsed.schema_version,
            )
            return updated.to_dict()

        saved = update_json(path, _bind, ensure_ascii=False, indent=2)
    return parse_identity(saved) or OwnerIdentity(
        owner_id=_valid_actor(default_owner_id) or LOCAL_OWNER_ACTOR,
        primary_space=_valid_space(default_space) or WEB_OWNER_SPACE,
    )
