"""讨论聊天室串内实况卡控制器（cards/council_card.py）：单张原位更新话题串内讨论卡，承接飞书串内插话、决断与停止点击，不向私聊顶层刷屏。"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from covey.app.card_lanes import after_ack
from covey.app.card_publish import digest_of
from covey.cards import council_card as view
from covey.core import model_council as store_mc, projects, web_sync
from covey.core.card_sequence import CardHandle, reserve
from covey.core.locks import resource_lock
from covey.core.state import read_json, read_object, write_json
from covey.core.topics import load_topic, topic_file

OWNER_ONLY = "owner_only"
OUTCOMES = {
    "decided": "council_decide",
    "stopped": "council_stop",
    "ended": "council_ended",
    "unknown": "council_unknown",
}

DISCUSS_RE = re.compile(r"^(?:/discuss|讨论[:：])\s*(.+)$", re.DOTALL | re.IGNORECASE)
DECIDE_TEXT_RE = re.compile(r"^(?:/decide|决断|请主模型决断|收敛决断)\s*(.*)$", re.DOTALL | re.IGNORECASE)
STOP_DISCUSS_RE = re.compile(r"^(?:/stop_discuss|/stop-discuss|停止讨论|结束讨论)\s*$", re.IGNORECASE)


def _update_card_fields(state_dir: Path, topic_id: str, council_id: str, **fields: Any) -> None:
    path = store_mc.council_path(state_dir, topic_id, council_id)
    if not path.is_file():
        return
    with resource_lock("record", path.absolute()):
        cur = read_json(path, {})
        if not cur or not cur.get("id"):
            return
        cur["card"] = {**(cur.get("card") or {}), **fields}
        write_json(path, cur, ensure_ascii=False)


class CouncilCards:
    """Renders and updates the single in-thread Feishu live card for chatroom councils, and claims its button clicks."""

    def __init__(self, runtime, topics, messenger, voice) -> None:
        self.runtime = runtime
        self.topics = topics
        self.messenger = messenger
        self.voice = voice

    def after_runner(self, gateway, job, ctx) -> None:
        """Bridge hook once a task runner exits (app/detached.py council_after): hand off checkpoint ``council``."""
        from covey.app import model_council

        model_council.after_runner(gateway, job, ctx)

    def refresh(self, ctx, topic_id: str, council_id: str, *, create: bool = True) -> bool:
        """Send or whole-card update the in-thread live card for ``council_id``. Never sends to private-chat top level."""
        if getattr(self.runtime, "in_runner", False) or ctx is None or getattr(ctx, "profile", None) is None:
            return False
        try:
            with resource_lock("council-card", f"{topic_id}:{council_id}"):
                return self._refresh(ctx, Path(ctx.state_dir), str(topic_id), str(council_id), create)
        except Exception as exc:  # noqa: BLE001 - never break council execution on card rendering
            self.runtime.log(f"council card refresh failed council={str(council_id)[:12]}: {type(exc).__name__}")
            return False

    def _refresh(self, ctx, state: Path, topic_id: str, cid: str, create: bool) -> bool:
        record = store_mc.load_council(state, topic_id, cid)
        if not record or record.get("mode") != "chatroom":
            return False
        tdata = load_topic(state, topic_id)
        chat = str(tdata.get("chat_id") or "")
        root_id = str(tdata.get("root_id") or "")
        if not chat or not root_id.startswith("om_"):
            # Strict anti-spam & quiet-topic guard: never post a chatroom live card without a real Feishu om_ thread root.
            return False
        place = projects.topic_project(state, topic_id) if projects.enabled() else None
        pid = place.id if (place is not None and place.role == projects.MEMBER) else ""
        wurl = web_sync.topic_url(topic_id, project_id=pid)
        card_view = {**store_mc.web_view(record), "topic_key": topic_id}
        built = view.council_card(card_view, web_url=wurl)
        digest = digest_of(built)
        saved = record.get("card") if isinstance(record.get("card"), dict) else {}
        if saved.get("message_id"):
            if saved.get("digest") != digest:
                return self._write(ctx, state, topic_id, cid, saved, built, digest)
            return True
        return bool(create and self._send(ctx, state, chat, root_id, topic_id, cid, saved, built, digest))

    def _send(self, ctx, state: Path, chat: str, root_id: str, topic_id: str, cid: str, saved: dict, built: dict, digest: str) -> bool:
        reused = bool(saved.get("card_id"))
        key = self.voice.key("council-card", cid)
        card_id, message = self.messenger.create_and_send_card(
            ctx.profile,
            chat,
            built,
            key,
            voice=self.voice,
            card_id=str(saved.get("card_id") or ""),
            on_created=lambda made: _update_card_fields(state, topic_id, cid, card_id=made),
            reply_to_message_id=root_id,
        )
        if not message:
            return False
        _update_card_fields(
            state,
            topic_id,
            cid,
            card_id=card_id,
            message_id=message,
            sequence=int(saved.get("sequence") or 0),
            digest="" if reused else digest,
            sent_at=time.time(),
        )
        return True

    def _write(self, ctx, state: Path, topic_id: str, cid: str, saved: dict, built: dict, digest: str) -> bool:
        card_id = str(saved.get("card_id") or "")
        if not card_id:
            return False
        handle = CardHandle(
            card_id,
            lambda sequence: _update_card_fields(state, topic_id, cid, sequence=sequence),
            saved.get("sequence"),
            shared=False,
        )
        with handle.lock:
            number = reserve(handle)
            result = self.messenger.put_card(
                ctx.profile,
                card_id,
                built,
                sequence=number,
                key=f"council-card-{cid[:12]}-{number}",
                timeout=3,
            )
        if result is None:
            return False
        _update_card_fields(state, topic_id, cid, digest=digest, wrote_at=time.time())
        return True

    def matches(self, raw: Any) -> bool:
        return isinstance(raw, dict) and raw.get("kind") in view.COUNCIL_KINDS

    def claim(self, ctx, event: dict[str, Any], raw: dict[str, Any], owner: bool):
        if not self.matches(raw):
            return None
        if not owner:
            return OWNER_ONLY
        from covey.app import model_council

        kind = str(raw.get("kind") or "")
        tid = str(raw.get("topic_id") or "")
        cid = str(raw.get("council_id") or "")
        chat = str(event.get("chat_id") or "")
        state = Path(ctx.state_dir)
        record = store_mc.load_council(state, tid, cid) if (tid and cid) else None
        tdata = load_topic(state, tid) if tid else {}
        if not record or (tdata.get("chat_id") and tdata.get("chat_id") != chat):
            return OUTCOMES["unknown"]
        if record.get("status") not in ("running", "awaiting_owner"):
            after_ack(lambda: self.refresh(ctx, tid, cid, create=False))
            return OUTCOMES["ended"]

        if kind == view.STOP_KIND:
            def _do_stop() -> None:
                model_council.stop_council(state, tid, cid)
                self.refresh(ctx, tid, cid, create=False)

            after_ack(_do_stop)
            return OUTCOMES["stopped"]

        def _do_decide() -> None:
            app_obj = (self.topics.apps or {}).get(str(tdata.get("harness_id") or self.topics.default))
            if app_obj is None:
                return
            env = getattr(self, "env", None)
            if env is not None:
                try:
                    model_council.decide_council(env, app_obj, state, chat, tid, cid)
                except ValueError as exc:
                    self.runtime.log(f"council card decide refused council={cid[:12]}: {exc}")
            self.refresh(ctx, tid, cid, create=False)

        after_ack(_do_decide)
        return OUTCOMES["decided"]


def maybe_handle_topic_message(
    bridge_app,
    ctx,
    chat_id: str,
    message_id: str,
    sender: str,
    text: str,
) -> bool:
    """Route Feishu thread replies into an active chatroom council (or launch one via ``讨论：...`` / ``/discuss ...``)."""
    state = Path(ctx.state_dir)
    topic_id = str(ctx.topic_id or "")
    if not topic_id or not bridge_app.runtime.access.is_owner(sender):
        return False
    from covey.core.butler import is_butler_topic
    if is_butler_topic(topic_id, chat_id):
        return False

    from covey.app import model_council

    # 1. Check if this topic has an active chatroom council waiting or running
    councils = store_mc.list_councils(state, topic_id, limit=4)
    active_chatroom = next(
        (c for c in reversed(councils) if c.get("mode") == "chatroom" and c.get("status") in ("running", "awaiting_owner")),
        None,
    )
    env = getattr(bridge_app.topics, "butler_env", None)
    if active_chatroom is not None and env is not None:
        cid = str(active_chatroom["id"])
        clean = str(text or "").strip()
        if not clean:
            return False
        # Never swallow @model subagent markers or unrelated slash commands
        if "covey-mention:model:" in clean:
            return False
        if STOP_DISCUSS_RE.match(clean):
            cards = getattr(env, "council_cards", None)
            touch = getattr(env, "web_touch", None)
            model_council.stop_council(state, topic_id, cid, on_update=lambda: (touch(topic_id) if callable(touch) else None, cards.refresh(ctx, topic_id, cid, create=False) if cards is not None else None))
            return True
        m_dec = DECIDE_TEXT_RE.match(clean)
        if clean.startswith("/") and not m_dec:
            return False
        meta = read_object(topic_file(state, topic_id))
        topic_title = str(meta.get("title") or "")
        raw_dir = str(meta.get("workdir") or getattr(ctx, "workdir", "") or "").strip()
        workdir = Path(raw_dir) if raw_dir else None
        cards = getattr(env, "council_cards", None)
        touch = getattr(env, "web_touch", None)

        def _sync() -> None:
            if callable(touch):
                touch(topic_id)
            if cards is not None:
                cards.refresh(ctx, topic_id, cid)

        try:
            if m_dec and active_chatroom.get("status") == "awaiting_owner":
                note_txt = m_dec.group(1).strip()
                model_council.decide_council(
                    env, bridge_app, state, chat_id, topic_id, cid, owner_note=note_txt, message_id=message_id, on_update=_sync
                )
            else:
                model_council.interject_council(
                    env,
                    bridge_app,
                    state,
                    chat_id,
                    topic_id,
                    cid,
                    clean,
                    message_id=message_id,
                    topic_title=topic_title,
                    workdir=workdir,
                    on_update=_sync,
                )
            return True
        except ValueError as exc:
            bridge_app.messenger.reply(ctx, chat_id, f"讨论室提示：{exc}", bridge_app.voice.key("council-err", message_id), voice=bridge_app.voice)
            return True

    # 2. Check if owner explicitly triggered a new chatroom via `/discuss ...` or `讨论：...`
    # Never trigger on @-mentions or subagent mention tokens.
    stripped = str(text or "").strip()
    if stripped.startswith("@") or "covey-mention:model:" in stripped:
        return False
    m_start = DISCUSS_RE.match(stripped)
    if m_start and env is not None:
        question = m_start.group(1).strip()
        if not question:
            return False
        from covey.app.launch_models import available_models
        from covey.app.web_launch import base_app

        _, base_ctx = base_app(env)
        catalog = available_models(env.topics, base_ctx)
        meta = read_object(topic_file(state, topic_id))
        cur_harness = str(meta.get("harness_id") or bridge_app.spec.name)
        picked: list[str] = []
        seen_harnesses: set[str] = set()
        for mkey, entry in catalog.items():
            h = str(entry.get("harness") or mkey.partition(":")[0])
            if h in seen_harnesses:
                continue
            if h != cur_harness or len(picked) < 2:
                picked.append(mkey)
                seen_harnesses.add(h)
            if len(picked) >= 3:
                break
        if not picked:
            picked = list(catalog.keys())[:2]
        if not picked:
            return False
        topic_title = str(meta.get("title") or "")
        raw_dir = str(meta.get("workdir") or getattr(ctx, "workdir", "") or "").strip()
        workdir = Path(raw_dir) if raw_dir else None
        cards = getattr(env, "council_cards", None)
        touch = getattr(env, "web_touch", None)
        cid = f"mc-fs-{message_id[-16:]}"

        def _sync_start() -> None:
            if callable(touch):
                touch(topic_id)
            if cards is not None:
                cards.refresh(ctx, topic_id, cid)

        try:
            model_council.start_council(
                env,
                bridge_app,
                state,
                chat_id,
                topic_id,
                f"fs-{message_id[-16:]}",
                {"text": question, "models": picked, "mode": "chatroom"},
                topic_title=topic_title,
                workdir=workdir,
                message_id_override=message_id,
                council_id_override=cid,
                on_update=_sync_start,
            )
            return True
        except ValueError as exc:
            bridge_app.messenger.reply(ctx, chat_id, f"无法开启讨论聊天室：{exc}", bridge_app.voice.key("council-err", message_id), voice=bridge_app.voice)
            return True

    return False
