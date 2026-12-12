"""What an ACP agent's failure means in Covey's failure codes (core/result.py): its error answer's code and words, then the
last words it wrote on stderr, by the agent's own ``error_map`` first and the words most agents use after
(core/failure_rules.py AGENT_WORDS); a spent quota by its ``quota_notice`` and when it is back (``quota``); a session it no
longer has by ACP's "resource not found" or its ``session_lost`` (``lost``).

ACP has no error codes of its own beyond JSON-RPC's (-32000 ``auth_required`` and -32002 ``resource not found`` are the
ones ACP names), so a rate limit or an expired login is told by what the agent says. Because ``-32000`` maps directly to
``authentication_error`` (never retried), agents must reserve ``-32000`` strictly for genuine authentication failures
(missing/expired login, HTTP 401/403) and report rate limits, timeouts or 5xx faults with non-``-32000`` codes (such as
``-32603`` or ``-32001``) so ``error_map`` and ``AGENT_WORDS`` can classify them into ``rate_limited`` / ``server_fault``.
A word list is a guess: a failure it cannot place is ``root_failed``, which is never retried (docs/harnesses.md ACP).
"""
from __future__ import annotations

import datetime as _dt
import json

from covey.core.failure_rules import AGENT_WORDS, Rules
from covey.core.limit_reset import relative_reset, reset_after, text_reset
from covey.core.result import ERROR_CODES

AUTH_REQUIRED = -32000  # ACP's ``auth_required``.
NOT_FOUND = -32002  # ACP's ``resource not found``: a session request naming a session the agent does not have.
INVALID_PARAMS = -32602  # JSON-RPC's: an agent that cannot apply a parameter (a system prompt it does not take).


def classify(agent, message, code=None, stderr="") -> str:
    """The failure code of an error of ``agent``: ``message`` is the error's words, ``code`` its JSON-RPC code."""
    if code == AUTH_REQUIRED:
        return "authentication_error"
    return (Rules.mapped(agent.error_map, ERROR_CODES) + AGENT_WORDS).first_of((message, stderr)) or "root_failed"


def parts(exc) -> list:
    """An error answer's words, each on its own: its message and what it attached (agy says "Session not found: <id>"
    there), so a dialect's expression anchored at the start (``^``) matches either."""
    data = getattr(exc, "data", None)
    attached = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False) if data not in (None, {}, []) else ""
    return [part for part in (str(exc), attached) if part]


def words_of(exc) -> str:
    """An error answer's words in one text (``parts``)."""
    return "\n".join(parts(exc))


def lost(agent, code=None, *texts) -> bool:
    """Whether an answer (its JSON-RPC ``code`` and words, ``texts``) says the agent no longer has the session."""
    return code == NOT_FOUND or any(agent.lost(text) for text in texts)


def quota(agent, texts, now):
    """(the words, their reset in epoch seconds or None) of the first of ``texts`` that is the agent's notice of a spent
    quota (``quota_notice``); ("", None) when none is."""
    for text in texts:
        found = agent.quota(text)
        if found is not None:
            return text, quota_reset(found, now)
    return "", None


def quota_reset(found, now):
    """When the quota a ``quota_notice`` match says is back: its ``reset`` group as a span ("2h30m0s"), an ISO time or a
    time of day with its zone ("4:20pm (UTC)"), else what the whole words say (core/limit_reset.py); None for none."""
    words = found.string
    group = found.groupdict().get("reset") if "reset" in found.re.groupindex else None
    if group:
        span = reset_after("resets in " + group, now)
        if span:
            return span
        try:
            at = _dt.datetime.fromisoformat(group.strip().replace("Z", "+00:00"))
            if at.tzinfo is not None:
                return at.timestamp()
        except ValueError:
            pass
        clock = text_reset("resets " + group, now)
        if clock:
            return clock
    return reset_after(words, now) or relative_reset(words, now) or text_reset(words, now)
