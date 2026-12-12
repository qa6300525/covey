"""Reading from Feishu through lark-cli: a message's detail (fetch_message_detail, message_item,
apply_message_metadata), a thread's or a chat's newest messages (list_thread_messages, list_container_messages), and the images and files a message
carries (download_resource)."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from covey.feishu import message_request
from covey.feishu.transport import CliFailed, cli_json, data_of, lark_argv, run_cli

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IncomingMedia:
    key: str
    kind: str
    local_path: Path | None = None
    error: str | None = None


def safe_slug(value: str, fallback: str = "media") -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", value).strip(".-")
    return (slug or fallback)[:120]


def download_resource(
    *,
    message_id: str,
    file_key: str,
    kind: str,
    media_dir: Path,
    profile: str | None = None,
    index: int = 1,
    name: str = "",
) -> IncomingMedia:
    media_dir.mkdir(parents=True, exist_ok=True)
    suffix = ".png" if kind == "image" else ".bin"
    named = Path(name).suffix.lower() if name else ""
    if re.fullmatch(r"\.[a-z0-9]{1,8}", named):
        suffix = named  # Keep the type visible to the model reading the file.
    output_name = f"{safe_slug(message_id)}-{index}-{safe_slug(file_key)}{suffix}"
    output_path = media_dir / output_name
    try:
        if output_path.is_file() and output_path.stat().st_size > 0:
            return IncomingMedia(key=file_key, kind=kind, local_path=output_path)
    except OSError as exc:
        _log.warning("download cache stat failed path=%s error=%s", output_path, exc)
    tmp_name = f".dl-{os.getpid()}-{uuid.uuid4().hex[:12]}{suffix}"
    tmp_path = media_dir / tmp_name
    argv = lark_argv(
        profile,
        "im",
        "+messages-resources-download",
        "--as",
        "bot",
        "--message-id",
        message_id,
        "--file-key",
        file_key,
        "--type",
        kind,
        "--output",
        f"./{tmp_name}",
        "--format",
        "json",
    )
    moved = False
    try:
        try:
            proc = run_cli(argv, runner=subprocess.run, cwd=str(media_dir), text=True, capture_output=True, timeout=60,
                           check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return IncomingMedia(key=file_key, kind=kind, error=_process_error(exc))
        if proc.returncode == 0 and tmp_path.is_file():
            try:
                size = tmp_path.stat().st_size
            except OSError as exc:
                return IncomingMedia(key=file_key, kind=kind, error=_process_error(exc))
            if size > 0:
                try:
                    os.replace(tmp_path, output_path)
                    moved = True
                except OSError as exc:
                    return IncomingMedia(key=file_key, kind=kind, error=_process_error(exc))
                return IncomingMedia(key=file_key, kind=kind, local_path=output_path)
            return IncomingMedia(key=file_key, kind=kind, error="downloaded resource is empty")
        detail = (proc.stderr or proc.stdout or f"download failed rc={proc.returncode}")[-500:]
        return IncomingMedia(key=file_key, kind=kind, error=detail.strip())
    finally:
        if not moved:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as exc:
                _log.warning("download temp cleanup failed path=%s error=%s", tmp_path, exc)


def _process_error(exc: Exception) -> str:
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"timed out after {exc.timeout:g}s"
    return str(exc)[-500:]


def fetch_detail_or_error(fetcher: Any, message_id: str, profile: str | None) -> dict[str, Any]:
    """A slow or missing lark-cli leaves the message without its detail; it never drops it."""
    try:
        return fetcher(message_id, profile)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": _process_error(exc)}


def fetch_message_detail(message_id: str, profile: str | None = None) -> dict[str, Any]:
    """Fetch a Feishu message detail payload through the raw OpenAPI escape hatch."""
    if not message_id:
        return {"ok": False, "error": "missing message_id"}
    params = {"user_id_type": "open_id", "card_msg_content_type": "user_card_content"}
    argv = lark_argv(profile, "api", "GET", f"/open-apis/im/v1/messages/{message_id}", "--as", "bot",
                     "--params", json.dumps(params, separators=(",", ":")), "--format", "json")
    try:
        payload = cli_json(argv, timeout=30, runner=message_request.read_runner(profile, message_id, params) or subprocess.run)
    except CliFailed as exc:
        proc = exc.proc
        return {"ok": False, "error": (proc.stderr or proc.stdout or f"rc={proc.returncode}")[-1000:]}
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"non-json response: {exc.doc[-1000:]}"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "unexpected response shape"}


def list_thread_messages(thread_id: str, profile: str | None = None, page_size: int = 50,
                         timeout: float = 30) -> list[dict[str, Any]]:
    """A thread's newest ``page_size`` messages, oldest first; [] when they cannot be read."""
    return list_container_messages("thread", thread_id, profile, page_size, timeout)[0]


# Feishu's answers for an app that lacks the permission to read a container's messages, as lark-cli prints them: the bot
# reads a group's messages, its threads' too, only with ``im:message.group_msg``, which a tenant admin approves
# (230027 "access denied for this bot operation" otherwise, lark-cli exit 3).
DENIED_CODES = ("99991672", "99991663", "230027")
DENIED, FAILED = "denied", "failed"
# Who reads: the bot, else the user himself (``im:message.group_msg:get_as_user``, the 代答's, with his login in the
# profile: docs/configuration.md COVEY_PROXY_PROFILE), who is in the groups the Bridge serves (app/access.py opens a group
# only with him in it). An identity Feishu refused is not tried again for DENIED_FOR seconds.
IDENTITIES = ("bot", "user")
DENIED_FOR = 3600
_denied_as: dict[tuple[str, str], float] = {}  # (profile, identity) -> when it may be tried again.
_denied_lock = threading.Lock()


def denied_by(text: str) -> bool:
    """Whether ``text`` (what a failed read printed) says the app lacks the permission, not that the read broke."""
    return any(code in text for code in DENIED_CODES) or "im:message.group_msg" in text


def forget_denied() -> None:
    with _denied_lock:
        _denied_as.clear()


def list_container_messages(container_type: str, container_id: str, profile: str | None = None, page_size: int = 50,
                            timeout: float = 30) -> tuple[list[dict[str, Any]], str]:
    """(the container's newest ``page_size`` messages oldest first, ''), or ([], DENIED) when neither identity
    (IDENTITIES) may read them, or ([], FAILED) when they cannot be read. ``container_type``: ``thread`` or ``chat``."""
    why = DENIED
    for identity in IDENTITIES:
        key = (str(profile or ""), identity)
        with _denied_lock:
            if time.time() < _denied_as.get(key, 0):
                continue
        items, why = _list_as(identity, container_type, container_id, profile, page_size, timeout)
        if why != DENIED:
            return items, why
        with _denied_lock:
            _denied_as[key] = time.time() + DENIED_FOR
        _log.info("message list denied as %s; not asked as it again for %ss", identity, DENIED_FOR)
    return [], why


def _list_as(identity, container_type, container_id, profile, page_size, timeout) -> tuple[list[dict[str, Any]], str]:
    params = {"container_id_type": container_type, "container_id": container_id, "sort_type": "ByCreateTimeDesc",
              "page_size": page_size}
    argv = lark_argv(profile, "api", "GET", "/open-apis/im/v1/messages", "--as", identity,
                     "--params", json.dumps(params, separators=(",", ":")), "--format", "json")
    try:
        payload = cli_json(argv, timeout=timeout)
    except CliFailed as exc:
        return [], DENIED if denied_by(f"{exc.proc.stdout or ''}\n{exc.proc.stderr or ''}") else FAILED
    except (json.JSONDecodeError, OSError, subprocess.SubprocessError):
        return [], FAILED
    if not isinstance(payload, dict):
        return [], FAILED
    code = payload.get("code")
    if code not in (None, 0, "0"):
        return [], DENIED if denied_by(json.dumps(payload, ensure_ascii=False)) else FAILED
    return list(reversed(message_items(payload))), ""


def message_items(detail: dict[str, Any]) -> list[dict[str, Any]]:
    data = data_of(detail)
    if not isinstance(data, dict):
        return []
    items = data.get("items")
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    item = data.get("item") or data.get("message")
    if isinstance(item, dict):
        return [item]
    return []


def message_item(detail: dict[str, Any], message_id: str = "") -> dict[str, Any] | None:
    for item in message_items(detail):
        item_id = str(item.get("message_id") or item.get("id") or "")
        if message_id and item_id == message_id:
            return item
    items = message_items(detail)
    return items[0] if items else None


def item_type(item: dict[str, Any]) -> str:
    return str(item.get("msg_type") or item.get("message_type") or "").strip()


def apply_message_metadata(event: dict[str, Any], item: dict[str, Any]) -> None:
    for key in ("message_id", "root_id", "parent_id", "thread_id", "chat_id", "create_time", "update_time", "upper_message_id"):
        value = item.get(key)
        if value not in (None, ""):
            event[key] = value
    msg_type = item_type(item)
    if msg_type:
        event["message_type"] = msg_type
    mentions = item.get("mentions")
    if isinstance(mentions, list) and mentions:
        event["mentions"] = mentions
    sender = item.get("sender")
    if isinstance(sender, dict) and sender:
        event["sender"] = sender
        sender_type = sender.get("sender_type") or sender.get("type")
        if sender_type:
            event["sender_type"] = sender_type


def fetch_resources(specs: list[tuple[str, str, str]], owners, *, media_dir: Path, profile: str | None, downloader: Any,
                    start: int = 0):
    """Each (kind, key, name) of ``specs`` downloaded, numbered on from ``start``: (kind, key, name, its
    IncomingMedia) from the first of ``owners`` (message IDs) that has it, else the last one's failure."""
    for index, (kind, key, name) in enumerate(specs, start + 1):
        for owner in owners:
            downloaded = downloader(message_id=owner, file_key=key, kind=kind, media_dir=media_dir, profile=profile,
                                    index=index, name=name)
            if downloaded.local_path:
                break
        yield kind, key, name, downloaded
