"""What a failure's words, or the structured code it came with, mean in Covey's failure codes (core/result.py
ERROR_CODES) or in a reason of the reader's own (a probe's): an ordered table of rows (``Rules``), the first row that
matches saying the code. Standard library only.

A row (``rule``) is a code and what says it: regular expressions over the words (any one of them), structured codes
(``typed``: an HTTP status, the name of a CLI's typed error), and words that unsay what the expressions say (``unless``:
a quota that resets by itself is a limit, not a spent one). A table's order is its precedence: a login before a limit,
a safety block before a quota. ``rules + other`` has ``other``'s rows after its own: an ACP agent's ``error_map``
(core/acp_agents.py, ``Rules.mapped``: only the rows whose code Covey knows) before AGENT_WORDS.

Each reader keeps the words it had: the tables differ in what they take and in their order (agy's "quota" is a spent one
only when it does not reset by itself, an ACP agent's always is; a probe's 403 is the network's, the background model's
says nothing), so one table for all would change what some failure says. Shared are:

- ``AGENT_WORDS``: what most agents say of a login, a spent quota, a limit or a server fault: all an ACP agent (no codes
  of its own beyond JSON-RPC's) is read by after its ``error_map`` (backends/acp/errors.py).
- ``CLI_WORDS``: a CLI's words of a failure it says only in text (a non-zero exit with no structured error), the
  environment's first, then the content's: the background model's questions (core/assist.py code_of_text,
  core/one_shot.py).
"""
from __future__ import annotations

import dataclasses
import re


@dataclasses.dataclass(frozen=True)
class Rule:
    code: str
    words: tuple = ()  # Compiled expressions: any one of them in the words says ``code``.
    typed: frozenset = frozenset()  # Structured codes that say it.
    unless: re.Pattern | None = None  # Words that unsay what ``words`` say (never what ``typed`` says).

    def says(self, text: str, typed=()) -> bool:
        """Whether ``text`` (the words) or one of ``typed`` (the structured codes the failure came with) says ``code``."""
        if any(_among(value, self.typed) for value in typed):
            return True
        return any(found.search(text) for found in self.words) and not (self.unless and self.unless.search(text))


def _among(value, values) -> bool:
    try:
        return value in values
    except TypeError:  # An unhashable value (a list, a dict) a CLI sent for a code is none of them.
        return False


def _compiled(pattern, flags):
    return pattern if isinstance(pattern, re.Pattern) else re.compile(pattern, flags)


def rule(code: str, *patterns, typed=(), unless=None, flags=re.I) -> Rule:
    """A row: ``code`` when any of ``patterns`` (compiled, or the source of one, compiled with ``flags``) is in the words
    and ``unless`` is not, or when the failure's structured code is one of ``typed``."""
    return Rule(code, tuple(_compiled(pattern, flags) for pattern in patterns), frozenset(typed),
                None if unless is None else _compiled(unless, flags))


class Rules:
    """An ordered table of rows (the module docstring)."""

    def __init__(self, rows=()):
        self.rows = tuple(rows)

    def __add__(self, other: "Rules") -> "Rules":
        return Rules((*self.rows, *other.rows))

    def first(self, text="", *typed) -> str:
        """The code of the first row ``text`` (the words, None for none) or ``typed`` (the structured codes) says; ''
        when none does."""
        text = str(text or "")
        return next((row.code for row in self.rows if row.says(text, typed)), "")

    def first_of(self, texts, *typed) -> str:
        """``first`` of each of ``texts`` in turn (the error's words, then the last words on stderr); '' when none says
        a code."""
        return next((code for code in (self.first(text, *typed) for text in texts) if code), "")

    @classmethod
    def mapped(cls, pairs, known) -> "Rules":
        """The table of ``pairs`` ((regular expression, code), as an ACP agent's ``error_map`` has them), each expression
        as it is written (no flags); a pair whose code is not one of ``known`` is left out."""
        return cls(Rule(code, (re.compile(expression),)) for expression, code in pairs if code in known)


# What most agents say of a login, a spent quota, a limit or a server fault (the module docstring).
AGENT_WORDS = Rules((
    rule("authentication_error", r"auth[_ ]?required|not (?:logged|signed) in|log ?in|sign ?in|unauthori[sz]ed|"
                                 r"invalid api key|credential|\b40[13]\b|permission denied"),
    rule("quota_exhausted", r"quota|insufficient|balance|billing|out of (?:usage|credits)|usage limit|\b402\b|payment"),
    rule("rate_limited", r"rate[ _-]?limit|too many requests|\b429\b|resource[ _]exhausted"),
    rule("server_fault", r"overload|\b50[0-4]\b|\b529\b|unavailable|timed? ?out|econn|enotfound|socket|"
                         r"connection (?:reset|closed|error)|network|stream (?:closed|disconnected)"),
))

# A CLI's own words of a failure it says only in text (the module docstring), matched on the words as they came, before
# they are cut and hidden.
CLI_WORDS = Rules((
    rule("policy_refusal", r"usage policy|content (?:management )?policy|safety (?:system|filter|review)|"
                           r"(?<!connection )(?<!econn)\brefus(?:al|ed)\b|flagged as potentially violating|invalid prompt|"
                           r"cyber ?policy|bio ?policy|stop_reason=refusal"),
    rule("authentication_error", r"\b401\b|unauthori[sz]ed|invalid api key|authentication|not logged in|"
                                 r"please (?:run )?/?login|oauth token|credential"),
    rule("quota_exhausted", r"\b402\b|quota exceeded|insufficient_quota|billing|credit balance|usage limit "
                            r"reached|out of credits|resource_exhausted"),
    rule("rate_limited", r"\b429\b|rate.?limit|too many requests"),
    rule("model_unavailable", r"model[_ ]not[_ ]found|unknown model|model .{0,40}(?:not (?:available|exist|"
                              r"supported)|does not exist)|no access to model"),
    rule("too_long", r"too long|context length|context window|too many tokens|maximum context"),
    rule("transport_error", r"connection (?:refused|reset|error|closed)|econnrefused|econnreset|"
                            r"failed to connect|network error|could not resolve|socket hang up|"
                            r"unable to connect|proxy error"),
    rule("server_fault", r"\b(?:500|502|503|504|529)\b|overloaded|internal server error|bad gateway|"
                         r"service unavailable"),
))
