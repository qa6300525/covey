"""Proxy replies (代答): Feishu as the owner sees it. A batch's saved and authorized reply is sent as the
owner by a sender, a module the extension hook ``proxy_sender`` (core/extensions.py) provides (``web_send``; the
company's is the sender tool, extensions/covey_internal/proxy_sender.py). Then read back as the owner with
lark-cli; the owner's chat is read to tell whether they answered a batch themselves. With no sender there is no
代答 entrance at all (``available``): no workers, no menu item, no tab. The browser (feishu/web_service.py) is
the acceptance page's alone.

Held by Proxy as ``web``. Whether a reply goes out at all, the batch's move to ``sending`` before it does,
and what becomes of it after (``finish_send``) are Proxy's (``send``, under Proxy.lock); here the sender runs,
outside every lock.
"""
from __future__ import annotations

import datetime
import re
import subprocess
import time

from covey.core import app_manifest, extensions, plugin_manifest, plugin_rpc, plugin_store
from covey.core import proxy as records
from covey.feishu.transport import CliFailed, cli_json, lark_argv

READ_BACKS = 4  # A sent reply the sender gave no om_ for: read back once a poll, on this many polls (repo review F5).
NO_SENDER = "没有代答发送器（没有启用提供它的扩展或插件）"
PLUGIN_LOGIN_POLL_SECONDS = 300


def available(state_dir=None) -> bool:
    """Whether this deployment has a legacy ``proxy_sender`` hook or an enabled v1 plugin with ``proxy_send``."""
    return extensions.hook("proxy_sender") is not None or app_manifest.find_proxy_plugin(state_dir) is not None


# An at tag in any spelling (repo review F1: the tool makes ``<at user_id="all">…</at>`` a real @, as the owner):
# with its name, or bare.
AT_TAG = re.compile(r"<\s*at\b([^>]*)>(.*?)<\s*/\s*at\s*>|<\s*at\b([^>]*?)/\s*>", re.I | re.S)
QUOTED = re.compile(r"""=\s*["']?([^"'\s/>]+)""")


def plain_mentions(text):
    """``text`` with every at tag as the plain text it shows: ``<at user_id="all">所有人</at>`` is ``@所有人``,
    a bare ``<at user_id="all"/>`` ``@all``. A reply never mentions anyone: the tool would, as the owner. Until
    none is left, so a tag a removed one leaves behind goes too."""
    def plain(match):
        name = " ".join((match[2] or "").split()) or next(iter(QUOTED.findall(match[1] or match[3] or "")), "")
        return name if name.startswith("@") else "@" + name
    while True:
        text, count = AT_TAG.subn(plain, text)
        if not count:
            return text


def minute(milliseconds):
    """'YYYY-MM-DD HH:MM' (local) of the tool's create_time; '' when there is none."""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(milliseconds) / 1000)) if milliseconds else ""
    except (TypeError, ValueError):
        return ""


def user_cli(profile, *args, timeout=60):
    """A lark-cli call as the owner (``profile``'s user login); its JSON, RuntimeError on failure."""
    try:
        return cli_json(lark_argv(profile, *args, "--as", "user", "--format", "json"), timeout=timeout,
                        runner=subprocess.run)
    except CliFailed as exc:
        raise RuntimeError(exc.reason(300) or f"lark-cli rc={exc.proc.returncode}") from None


def iso(seconds):
    """Local time as lark-cli's --start takes it: ISO 8601 with a +08:00 offset (not +0800)."""
    return datetime.datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def message_epoch(text):
    """Seconds of a create_time the shortcuts print (local 'YYYY-MM-DD HH:MM'); 0 when unreadable."""
    try:
        return time.mktime(time.strptime(str(text)[:16], "%Y-%m-%d %H:%M"))
    except ValueError:
        return 0


def clock(text):
    """HH:MM of a create_time the shortcuts print; now when it is unreadable."""
    return time.strftime("%H:%M", time.localtime(message_epoch(text) or time.time()))


class NullLogin:
    """The login side of a deployment without a sender: nothing to check, nothing to prune."""

    status_next = 0.0
    login_seen = None

    def __init__(self, proxy=None) -> None:
        self.proxy = proxy

    def check_login(self, ctx, settings):
        return None

    def login_gone(self, ctx):
        return None

    def login_back(self, ctx):
        return None

    def prune_web_caches(self, ctx):
        return None


class PluginProxySender:
    """Generic proxy/owner-send sender delegating to an enabled v1 plugin's ``connector.send_proxy`` RPC."""

    def __init__(self, proxy, plugin_id: str = "") -> None:
        self.proxy = proxy
        self.plugin_id = str(plugin_id or "").strip()

    def _resolve_plugin(self, state_dir) -> tuple[str, plugin_manifest.Manifest] | None:
        if self.plugin_id:
            try:
                paths = app_manifest.plugin_paths_for(state_dir)
                rec = plugin_store.get_installed(paths, self.plugin_id)
                if rec and rec.get("enabled"):
                    ver = str(rec.get("current_version") or "").strip()
                    if ver:
                        return self.plugin_id, plugin_manifest.load_manifest(paths.plugin_version_dir(self.plugin_id, ver))
            except Exception:  # noqa: BLE001 - fall back to dynamic scan
                pass
        return app_manifest.find_proxy_plugin(state_dir)

    def _supervisor(self):
        mgr = getattr(self.proxy.runtime, "plugins", None)
        return getattr(mgr, "supervisor", None) if mgr is not None else None

    def web_send(self, ctx, settings, contact, batch, reply):
        found = self._resolve_plugin(ctx.state_dir)
        if found is None:
            return {"ok": False, "submitted": False, "type": "launch", "error": NO_SENDER}
        pid, _ = found
        supervisor = self._supervisor()
        if supervisor is None:
            return {"ok": False, "submitted": False, "type": "launch", "error": f"插件运行管理器尚未就绪（{pid}）"}
        attempts = int(batch.get("attempts") or 1)
        payload = {
            "ref": f"proxy-{batch['id']}-{attempts}",
            "chat_id": str(contact.get("chat_id") or ""),
            "user_id": str(contact.get("target") or ""),
            "text": str(reply or ""),
        }
        if contact.get("kind") == "group" and batch.get("messages"):
            anchor = records.anchor(batch)
            payload["reply_to"] = str(anchor.get("id") or "")
            payload["root_id"] = str(anchor.get("root_id") or "")
            payload["in_thread"] = not records.listed(anchor)
        try:
            resp = supervisor.call(pid, "connector.send_proxy", payload, is_write=True)
        except plugin_rpc.PluginRpcError as exc:
            if exc.code == plugin_rpc.ERR_AUTH_EXPIRED or exc.kind == "auth_expired":
                return {"ok": False, "submitted": False, "type": "auth", "error": str(exc) or "插件登录态已失效"}
            if exc.code in (plugin_rpc.ERR_SEND_NOT_SENT, plugin_rpc.ERR_RATE_LIMITED) or exc.sent == "no":
                return {"ok": False, "submitted": False, "type": "failed", "error": str(exc) or "发送未完成"}
            return {"ok": False, "submitted": True, "type": "unknown_result", "error": str(exc) or "发送结果不确定"}
        except (plugin_rpc.RpcTimeoutError, plugin_rpc.RpcClosedError) as exc:
            return {"ok": False, "submitted": True, "type": "unknown_result", "error": str(exc) or "插件通信中断"}
        except Exception as exc:  # noqa: BLE001 - unknown failure defaults to uncertain to prevent duplicate sends
            return {"ok": False, "submitted": True, "type": "unknown_result", "error": f"插件发送异常：{type(exc).__name__}"}

        if not isinstance(resp, dict):
            return {"ok": False, "submitted": True, "type": "unknown_result", "error": "插件返回格式异常"}
        outcome = str(resp.get("outcome") or "").strip().upper()
        if outcome == "SENT":
            return {
                "ok": True,
                "submitted": True,
                "message_id": str(resp.get("message_id") or ""),
                "create_time": resp.get("create_time") or "",
            }
        err = str(resp.get("error_text") or "").strip()
        err_code = str(resp.get("error_code") or "").strip()
        if outcome == "NOT_SENT":
            kind = "auth" if err_code == "auth_expired" else "failed"
            return {"ok": False, "submitted": False, "type": kind, "error": err or "代答未发出"}
        return {"ok": False, "submitted": True, "type": "unknown_result", "error": err or "代答状态不确定"}

    def problems(self, ctx, settings):
        found = self._resolve_plugin(getattr(ctx, "state_dir", None))
        if found is None:
            return [NO_SENDER]
        pid, manifest = found
        out: list[str] = []
        supervisor = self._supervisor()
        if supervisor is not None:
            snap = supervisor.get_managed(pid).snapshot()
            proc_status = str(snap.get("status") or "")
            auth_state = str(snap.get("auth_state") or "")
            if proc_status in ("error_paused", "incompatible"):
                out.append(f"插件 {manifest.name} 处于异常状态（{proc_status}），请到设置 → 插件查看")
            if auth_state in ("expired", "signed_out"):
                out.append(f"插件 {manifest.name} 未登录或登录已失效，请到设置 → 插件完成扫码登录")
        return out


class PluginProxyLogin:
    """Login status tracker backed by an enabled v1 proxy plugin's runtime/connection state."""

    WEB_QR = False

    def __init__(self, proxy, plugin_id: str = "") -> None:
        self.proxy = proxy
        self.plugin_id = str(plugin_id or "").strip()
        self.status_next = 0.0
        self.login_seen = None
        self._gone_notified = False

    def _inspect_signed_in(self, ctx) -> bool | None:
        found = app_manifest.find_proxy_plugin(ctx.state_dir)
        if found is None:
            return None
        pid, manifest = found
        mgr = getattr(self.proxy.runtime, "plugins", None)
        supervisor = getattr(mgr, "supervisor", None) if mgr is not None else None
        if supervisor is not None:
            snap = supervisor.get_managed(pid).snapshot()
            state = str(snap.get("auth_state") or "")
            if state == "signed_in":
                return True
            if state in ("expired", "signed_out"):
                return False
        if manifest.auth is not None:
            try:
                paths = app_manifest.plugin_paths_for(ctx.state_dir)
                owned, shared = plugin_store.connections_for_plugin(paths, pid)
                prov = manifest.auth.connection_provider
                conns = [c for c in owned + shared if not prov or c.get("provider") == prov]
                if conns:
                    return any(c.get("auth_state") == "signed_in" for c in conns)
            except Exception:  # noqa: BLE001 - best-effort read
                pass
        return None

    def check_login(self, ctx, settings):
        now = time.time()
        if now < self.status_next:
            return None
        self.status_next = now + PLUGIN_LOGIN_POLL_SECONDS
        ok = self._inspect_signed_in(ctx)
        if ok is None:
            return None
        prev = self.login_seen[0] if self.login_seen else None
        self.login_seen = (ok, now)
        if ok and prev is False:
            self.login_back(ctx)
        elif not ok:
            self.login_gone(ctx)
        return ok

    def login_gone(self, ctx):
        self.login_seen = (False, time.time())
        if not self._gone_notified:
            self._gone_notified = True
            self.proxy.runtime.log("proxy plugin login expired or signed out")

    def login_back(self, ctx):
        self.login_seen = (True, time.time())
        was_gone = self._gone_notified
        self._gone_notified = False
        if was_gone:
            self.proxy.send_again(ctx)

    def prune_web_caches(self, ctx):
        return None


class ProxySend:
    """Reading what the owner's chat shows, and the sender (v1 plugin preferred, else legacy ``proxy_sender`` hook)."""

    def __init__(self, proxy, sender=None) -> None:
        self.proxy = proxy
        self.sender = sender
        self._plugin_sender = PluginProxySender(proxy)
        self.reads = {}  # Batch id: read-backs left for a sent reply without its om_ (``read_backs``).

    def _active_sender(self, state_dir=None):
        if app_manifest.find_proxy_plugin(state_dir) is not None:
            return self._plugin_sender
        if self.sender is not None:
            return self.sender
        hook = extensions.hook("proxy_sender")
        if hook is not None:
            self.sender = hook.Sender(self.proxy)
            return self.sender
        return None

    def web_send(self, ctx, settings, contact, batch, reply):
        """``reply`` sent as the owner by the active sender, its result ``finish_send``'s (docs/proxy.md)."""
        active = self._active_sender(getattr(ctx, "state_dir", None))
        if active is None:
            return {"ok": False, "submitted": False, "type": "launch", "error": NO_SENDER}
        return active.web_send(ctx, settings, contact, batch, reply)

    def run_tool(self, settings, args, *, cwd, timeout, on_line=None):
        if self.sender is None:
            raise RuntimeError(NO_SENDER)
        return self.sender.run_tool(settings, args, cwd=cwd, timeout=timeout, on_line=on_line)

    def problems(self, ctx, settings):
        """What keeps the sender from sending, for 代答 状态 and the 代答设置 card."""
        active = self._active_sender(getattr(ctx, "state_dir", None))
        return [NO_SENDER] if active is None else active.problems(ctx, settings)

    def chat_messages(self, settings, contact, start, *, timeout):
        """The messages lark-cli lists of the owner's chat with ``contact`` from ``start`` on, as the owner
        (+chat-messages-list); RuntimeError when it fails. ProxyIntake.list_chat takes them in, ``replies`` reads back."""
        chat_id = contact.get("chat_id") or contact["target"]
        return records.search_messages(
            user_cli(settings["user_profile"], "im", "+chat-messages-list", "--chat-id", chat_id, "--start", iso(start),
                     "--page-size", "50", "--no-reactions", timeout=timeout))

    def recent_chat(self, settings, contact, limit=records.RECENT_MESSAGES):
        """The chat's newest ``limit`` messages as the owner, oldest first (core/proxy.py incoming), the owner's
        own among them, for a batch's prompt; [] when the read fails, and the prompt asks the model to read it."""
        chat_id = contact.get("chat_id") or contact["target"]
        try:
            items = records.search_messages(
                user_cli(settings["user_profile"], "im", "+chat-messages-list", "--chat-id", chat_id, "--order", "desc",
                         "--page-size", str(limit), "--no-reactions", timeout=30))
        except RuntimeError as exc:
            self.proxy.runtime.log(f"proxy recent chat unread contact={records.digest(contact['key'])[:8]}: {str(exc)[:200]}")
            return []
        return [records.incoming(item) for item in reversed(items)]

    def replies(self, settings, contact, start):
        """chat_messages as core/proxy.py incoming, each with the message it replies to (``reply_to``)."""
        return [records.incoming(item) | {"reply_to": str(item.get("reply_to") or "")}
                for item in self.chat_messages(settings, contact, start, timeout=60)]

    def read_back(self, settings, contact, batch, tries=4):
        """The owner's message carrying ``batch``'s reply (core/proxy.py incoming: its id, time…), {} when
        it does not show in ``tries`` reads 15 s apart. In a group it replies to the message sender replied to."""
        anchor = records.anchor(batch)["id"]
        for attempt in range(tries):
            if attempt and self.proxy.runtime.shutdown.wait(15):
                break
            try:
                messages = self.replies(settings, contact, float(batch["send_started_at"]) - 120)
            except RuntimeError:
                continue
            for message in messages:
                if (message["sender_id"] == settings["owner_user_id"]
                        and records.squash(message["content"]) == records.squash(batch["reply"])
                        and (contact["kind"] == "p2p" or message["reply_to"] == anchor)):
                    return message
        return {}

    def read_backs(self, ctx, settings, contacts):
        """Each sent reply the tool gave no om_ for (``reads``) read back once more, its om_ written to the batch
        when it shows (``owner_replied`` tells the proxy's own messages by it, till then by their text). Each
        poll; READ_BACKS reads in all."""
        for batch_id, left in list(self.reads.items()):
            batch = records.read_batch(ctx.state_dir, batch_id)
            contact = contacts.get(batch["contact"]) if batch else None
            if contact is None or batch["status"] != "sent" or batch.get("sent_message_id"):
                self.reads.pop(batch_id, None)
                continue
            found = self.read_back(settings, contact, batch, tries=1)
            if found or left <= 1:
                self.reads.pop(batch_id, None)
            else:
                self.reads[batch_id] = left - 1
            if found:
                self.proxy.update(ctx, batch, sent_message_id=found["id"])

    def owner_replied(self, ctx, settings, contact, batch):
        """Whether the owner answered the batch themselves: in a private chat any later message of theirs,
        in a group a reply to one of its messages. Messages this proxy sent do not count: those read back
        by their id, those that may have gone out (uncertain) or went out without one by their text."""
        ids = {m["id"] for m in batch["messages"]}
        positions = [int(m["position"]) for m in batch["messages"] if m["position"] and records.listed(m)]
        newest = max(message_epoch(m["time"]) for m in batch["messages"])
        sent, maybe = records.proxy_sent(ctx.state_dir, contact["key"])
        try:
            messages = self.replies(settings, contact, message_epoch(batch["messages"][0]["time"]) - 120)
        except RuntimeError:
            return False

        def later(message):
            # By position when both are in the chat's main list; else (a thread's replies are -3 there) by the
            # minute it was sent: the owner's message before a batch of thread replies once counted as their
            # answer, and the batch went unanswered unsaid (repo review D9).
            if positions and message["position"] and records.listed(message):
                return int(message["position"]) > max(positions)
            return message_epoch(message["time"]) > newest
        return any(m["sender_id"] == settings["owner_user_id"] and m["id"] not in sent
                   and records.squash(m["content"]) not in maybe
                   and (m["reply_to"] in ids if contact["kind"] == "group" else later(m))
                   for m in messages)
