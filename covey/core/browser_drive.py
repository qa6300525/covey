"""Who may drive one page of the 常驻浏览器 (service/browser_host.py): nobody, the topic's Harness or the owner, one at a time.

The rules (docs/browser.md 驾驶权):

- ``free``: nobody holds the page. A Harness call takes it (``harness``) and keeps it while it goes on calling; HARNESS_LEASE
  seconds after its last call ended (never while one runs) the page is free again.
- ``human``: the owner took over (``takeover``), at once, whatever the Harness was doing. A Harness call waits for the page
  and does not take it; the owner gives it back with ``release`` (a note the Harness reads), or, having done nothing for
  HUMAN_IDLE seconds, is warned once (``warned``) and after HUMAN_GRACE more it goes back by itself.
- A Harness asks rather than takes: ``ask`` puts a request on the page, ``handoff`` (请人接手: the owner takes over, does
  what was asked, gives the page back) or ``confirm`` (a click or key that changes data waits for the owner's yes or no).
  ``answer`` settles a request; giving the page back settles every handoff request with ``done`` and the release note
  (with none to settle, the Harness's next call reads the note), and a handoff answered ``done`` gives the page back. A
  request nobody answers for REQUEST_TTL seconds is refused, so a turn that went away pins no page.

Plain data and the clock (``time.monotonic``) only: the service waits on it, the page's later views read it. Standard
library only.
"""
from __future__ import annotations

import dataclasses
import re
import secrets
import time

FREE, HARNESS, HUMAN = "free", "harness", "human"
HANDOFF, CONFIRM = "handoff", "confirm"
APPROVE, DENY, DONE = "approve", "deny", "done"
DECISIONS = {HANDOFF: (DONE, DENY), CONFIRM: (APPROVE, DENY)}
HARNESS_LEASE = 20.0
HUMAN_IDLE = 180.0
HUMAN_GRACE = 60.0
REQUEST_TTL = 1800.0
AUTO_NOTE = "用户 {minutes} 分钟没操作，页面自动交还给你"
EXPIRED_NOTE = "等了 {minutes} 分钟没人回答，请求作废了"

# What a click's or a key's target says when the action changes data: submitting a form, sending, approving, deleting.
WRITE_WORDS = re.compile(
    r"提交|发送|发布|发出|确认|确定|审批|批准|同意|通过|拒绝|驳回|删除|移除|清空|保存|支付|付款|购买|下单|转账|合并|撤回|"
    r"\b(?:submit|send|post|publish|approve|reject|deny|delete|remove|save|pay|purchase|order|confirm|merge|transfer)\b",
    re.IGNORECASE)
SEARCH_WORDS = re.compile(r"搜索|查找|查询|筛选|过滤|\bsearch\b|\bfind\b|\bfilter\b", re.IGNORECASE)
NAME_CHARS = 30


def clip(text, limit: int) -> str:
    """``text`` on one line, cut at ``limit`` characters with an ellipsis when it is longer."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


@dataclasses.dataclass
class Request:
    id: str
    kind: str
    reason: str
    at: float
    action: dict | None = None  # A confirm request's held action ({"name", "args"}), run once the owner says yes.
    decision: str = ""
    note: str = ""

    def view(self) -> dict:
        return {"id": self.id, "kind": self.kind, "reason": self.reason, "age": round(time.monotonic() - self.at),
                "decision": self.decision}


class Drive:
    """One page's driver and requests. Every method is called with the service's event loop, one at a time."""

    def __init__(self):
        self.state = FREE
        self.since = time.monotonic()
        self.last = self.since  # The holder's last call or input.
        self.warned = False
        self.active = 0  # Harness calls under way: the lease does not run out under them.
        self.note = ""  # The owner's words at giving the page back with no handoff to settle, for the next call.
        self.requests: dict[str, Request] = {}
        self.version = 0  # Bumped at every change: what a waiter or a state file compares.

    def _move(self, state: str) -> None:
        if state != self.state:
            self.state, self.since = state, time.monotonic()
        self.warned = False
        self.version += 1

    # The Harness -------------------------------------------------------------------------------

    def harness_take(self) -> bool:
        """The Harness's call may drive the page now: it holds it from here (True), unless the owner does (False)."""
        if self.state == HUMAN:
            return False
        if self.state == FREE:
            self._move(HARNESS)
        self.last = time.monotonic()
        self.active += 1
        return True

    def harness_done(self) -> None:
        """A Harness call that took the page has ended: the lease runs from now."""
        self.active = max(0, self.active - 1)
        if self.state == HARNESS:
            self.last = time.monotonic()

    def take_note(self) -> str:
        """The owner's note at giving the page back that no handoff took, once."""
        note, self.note = self.note, ""
        return note

    def ask(self, kind: str, reason: str, action: dict | None = None) -> Request:
        request = Request(secrets.token_hex(4), kind, clip(reason, 200), time.monotonic(), action)
        self.requests[request.id] = request
        self.version += 1
        return request

    def pending(self) -> list[Request]:
        return [request for request in self.requests.values() if not request.decision]

    def claim(self, request_id: str) -> bool:
        """Take a settled request off the page to act on it: True for the one caller that does."""
        if self.requests.pop(request_id, None) is None:
            return False
        self.version += 1
        return True

    def refuse_all(self, note: str) -> None:
        """Every open request refused with ``note`` (its page went)."""
        for request in self.pending():
            request.decision, request.note = DENY, note
        self.version += 1

    # The owner -----------------------------------------------------------------------------------

    def takeover(self) -> None:
        self._move(HUMAN)
        self.last = time.monotonic()

    def touch(self) -> bool:
        """The owner's input: True when they hold the page (the input may go to it)."""
        if self.state != HUMAN:
            return False
        self.last, self.warned = time.monotonic(), False
        return True

    def release(self, note: str = "") -> list[Request]:
        """The owner gives the page back: free, and each open handoff request done with ``note``. Those requests."""
        settled = []
        for request in self.pending():
            if request.kind == HANDOFF:
                request.decision, request.note = DONE, note
                settled.append(request)
        self.note = "" if settled else clip(note, 500)
        self._move(FREE)
        return settled

    def answer(self, request_id: str, decision: str, note: str = "") -> Request:
        """Settle one open request; ValueError for an unknown or settled one or a decision its kind has not."""
        request = self.requests.get(request_id)
        if request is None or request.decision:
            raise ValueError("没有这个待办请求，或已经处理过了")
        if decision not in DECISIONS[request.kind]:
            raise ValueError(f"{request.kind} 请求只能 {' 或 '.join(DECISIONS[request.kind])}")
        request.decision, request.note = decision, clip(note, 500)
        self.version += 1
        if request.kind == HANDOFF and decision == DONE and self.state == HUMAN:
            self.release(request.note)  # Done with what was asked: the page goes back with it.
            self.note = ""  # The request carries the words.
        return request

    # Time ----------------------------------------------------------------------------------------

    def tick(self) -> str:
        """Move on with time: '' nothing, ``lease`` (the Harness's hold ran out), ``warn`` (the owner idle, told once),
        ``returned`` (the owner idle past the grace: the page is back, handoff requests done with AUTO_NOTE) or ``expired``
        (a request nobody answered for REQUEST_TTL seconds refused; settled ones that old are dropped)."""
        now = time.monotonic()
        expired = False
        for request in list(self.requests.values()):
            if not request.decision and now - request.at >= REQUEST_TTL:
                request.decision, request.note = DENY, EXPIRED_NOTE.format(minutes=round(REQUEST_TTL / 60))
                expired = True
            elif request.decision and now - request.at >= 2 * REQUEST_TTL:
                del self.requests[request.id]
        if expired:
            self.version += 1
        idle = now - self.last
        if self.state == HARNESS and not self.active and idle >= HARNESS_LEASE:
            self._move(FREE)
            return "lease"
        if self.state != HUMAN:
            return "expired" if expired else ""
        if idle >= HUMAN_IDLE + HUMAN_GRACE:
            self.release(AUTO_NOTE.format(minutes=round(idle / 60)))
            return "returned"
        if idle >= HUMAN_IDLE and not self.warned:
            self.warned = True
            self.version += 1
            return "warn"
        return "expired" if expired else ""

    def view(self) -> dict:
        idle = time.monotonic() - self.last
        return {"state": self.state, "since": round(time.monotonic() - self.since), "idle": round(idle),
                "warned": self.warned, "returns_in": round(max(0.0, HUMAN_IDLE + HUMAN_GRACE - idle)) if self.state == HUMAN else None,
                "requests": [request.view() for request in self.pending()]}


# Inputs that are pressed, not typed into: Space and Enter on them do what a click does.
PRESSED_INPUTS = frozenset({"submit", "button", "reset", "image", "checkbox", "radio"})
KEY_WORDS = {"press": "按回车", "space": "按空格"}


def key_action(key: str) -> str:
    """What pressing ``key`` (Playwright's name, modifiers before a ``+``: ``Enter``, ``Control+Enter``, ``Space``) does to the
    focused element, as write_reason reads it: ``press`` for Enter (sends a chat box, submits a form, clicks a button),
    ``space`` for Space (clicks a button, types into a field), '' for any other key."""
    last = key if len(key) == 1 else key.rsplit("+", 1)[-1]
    if last in ("\r", "\n") or last.lower() in ("enter", "numpadenter"):
        return "press"
    return "space" if last == " " or last.lower() == "space" else ""


def write_reason(action: str, target: dict) -> str:
    """Why ``action`` (``click``; ``submit``, typing then Enter; ``press``, Enter; ``space``, Space: key_action) on ``target``
    (what the page's script said of the element: tag, type, role, name, in_form, editable, hint — its enterkeyhint) changes
    data, so the owner confirms it first; '' when it does not look so. A key on a button does what a click on it does, so
    it asks what the click would; Enter in any field but a search box asks too (a chat box needs no form to send), Space
    there only types."""
    tag, kind = str(target.get("tag") or "").lower(), str(target.get("type") or "").lower()
    name = " ".join(str(target.get("name") or "").split())
    shown = clip(name, NAME_CHARS)
    clicked = ""
    if kind == "submit" and tag in ("button", "input"):
        clicked = f"点击提交按钮『{shown or kind}』"
    elif tag == "button" and not kind and target.get("in_form"):
        clicked = f"点击表单里的按钮『{shown}』"
    elif WRITE_WORDS.search(name):
        clicked = f"点击『{shown}』"
    typed = target.get("editable") and not (tag == "input" and kind in PRESSED_INPUTS)
    if action == "click":
        return clicked
    if action == "space":
        return "" if typed or not clicked else KEY_WORDS[action] + clicked
    if action in ("submit", "press"):
        if (kind == "search" or str(target.get("role") or "") in ("searchbox", "combobox")
                or str(target.get("hint") or "").lower() == "search" or SEARCH_WORDS.search(name)):
            return ""  # Enter in a search box looks something up.
        if typed:
            return f"在输入框里按回车发出内容（{shown or tag}）"
        if clicked:
            return KEY_WORDS["press"] + clicked
        if target.get("in_form"):
            return f"在表单里按回车提交（{shown or tag}）"
    return ""
