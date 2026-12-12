"""What an ACP agent offered in ``initialize`` (Offer), what Covey declares to it (``client_capabilities``), and what the
offer lights of Covey's capabilities (``lit``); the last offer of each agent kept for the next turn (``save``, ``saved``).

A Harness's capabilities are asked before its turn starts (the cards, the launch, the steering and question gates), while
an agent says what it can only once its process answered ``initialize``. So each turn's answer is kept, under the state's
``acp-offers/<agent>.json`` with the command it came from, and the next turn's capabilities are read off it: an agent
lights up from its first turn on, and a new version of it (the same command answering otherwise) from the turn after it
changed. A turn goes by its own process's answer whatever was saved (backends/acp/bridge.py), so a capability saved but no
longer offered is never used: rules meant for the system level go in the prompt instead.

What an offer lights (docs/harnesses.md ACP):

- ``sessionCapabilities.resume``: a topic's session is resumed (``session/resume``, no history replayed); else loaded
  (``loadSession``), as before. No capability field: it is how the session opens.
- ``promptCapabilities.image``, unless the agent's ``drops_images``: images go with the prompt (``image_bytes``).
- ``sessionCapabilities.systemPrompt``: the Bridge's rules at the system level (``system_instructions``), kept by the
  session from its start until a compaction (``system_refresh`` "compaction": the protocol has load and resume send the
  same one and lets an agent take a new one only at its next compaction).
- ``_meta.steering.supported`` (the ``_session/steering`` extension): a supplement into the running turn (``steering``).
- ``sessionCapabilities.fork``: a fork copies the session (``native_fork``).
- ``retry``: rate limits and transient server faults (``RATE_LIMITED``, ``SERVER_FAULT``) are always eligible for
  automatic retry (app/turns/auto_retry.py), regardless of what ``initialize`` offered.
- live questions (``elicitation/create`` forms and the agent's ``question_requests``) when the roster keeps an ACP turn
  open on its questions (core/roster.py ``live_questions``), regardless of ``initialize`` offer: ``elicitation.form`` is
  declared to the agent and answers go back into the running turn.
- ``mcpCapabilities``: the turn's MCP servers (``options["mcp_config"]``) are handed on. ``bridge_tools`` stays off: the
  butler and a lead are never moved onto an agent by what it says.
- ``read_only``, ``collab``: never by the offer; only the agent's ``verified`` (core/acp_agents.py) turns them on
  (``collab`` needs ``read_only`` there too: a 协作 ask is held to reading).

Compaction, subagents and usage are shown as the agent reports them (backends/acp/events.py) and light nothing: Covey's
``compaction`` is a compaction the Bridge asks for before a turn, which ACP has no method for.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

from covey.core import gates
from covey.core.attachments import MAX_IMAGE_BYTES
from covey.core.harness import HarnessCapabilities
from covey.core.state import read_json, write_json

OFFERS = "acp-offers"
REFRESH = "compaction"  # How a session keeps its system prompt (HarnessCapabilities.system_refresh).
RETRY = frozenset({gates.RATE_LIMITED, gates.SERVER_FAULT})


def _has(value) -> bool:
    """An ACP capability that is an object: given and not null ({} is on)."""
    return isinstance(value, dict)


@dataclasses.dataclass(frozen=True)
class Offer:
    """What one agent said of itself in ``initialize``: each flag the protocol's own place for it."""
    load: bool = False
    resume: bool = False
    image: bool = False
    mcp: bool = False  # mcpCapabilities given (stdio needs none; http, sse are its fields)
    mcp_http: bool = False
    mcp_sse: bool = False
    system_prompt: bool = False
    steering: bool = False
    fork: bool = False
    close: bool = False

    @classmethod
    def of(cls, result) -> "Offer":
        """The offer of an ``initialize`` answer (its ``agentCapabilities`` and its top-level ``_meta``)."""
        result = result if isinstance(result, dict) else {}
        caps = result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}
        prompt = caps.get("promptCapabilities") if isinstance(caps.get("promptCapabilities"), dict) else {}
        session = caps.get("sessionCapabilities") if isinstance(caps.get("sessionCapabilities"), dict) else {}
        mcp = caps.get("mcpCapabilities")
        meta = result.get("_meta") if isinstance(result.get("_meta"), dict) else {}
        steering = meta.get("steering") if isinstance(meta.get("steering"), dict) else {}
        return cls(load=caps.get("loadSession") is True, resume=_has(session.get("resume")), image=prompt.get("image") is True,
                   mcp=isinstance(mcp, dict), mcp_http=isinstance(mcp, dict) and mcp.get("http") is True,
                   mcp_sse=isinstance(mcp, dict) and mcp.get("sse") is True,
                   system_prompt=_has(session.get("systemPrompt")), steering=steering.get("supported") is True,
                   fork=_has(session.get("fork")), close=_has(session.get("close")))

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, value) -> "Offer":
        names = {field.name for field in dataclasses.fields(cls)}
        value = value if isinstance(value, dict) else {}
        return cls(**{name: value[name] is True for name in names if name in value})


def client_capabilities(*, questions: bool) -> dict:
    """What Covey says it can in ``initialize``: no file system and no terminal of its own (the agent uses its own), the
    session's compaction and notices and the subagents shown as they come, and form questions only when ``questions``
    (the roster keeps an ACP turn open on them and the turn may ask)."""
    caps = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
            "session": {"compaction": {}, "notices": {}}, "subagents": {}}
    if questions:
        caps["elicitation"] = {"form": {}}
    return caps


def lit(agent, offer, *, live_questions=False) -> HarnessCapabilities:
    """Covey's capabilities of a turn on ``agent`` (core/acp_agents.py) that offered ``offer`` (None: nothing known yet,
    the defaults). ``live_questions``: whether the roster keeps an ACP turn open on its questions."""
    # A 协作 ask is held to reading as well (app/turns/tool_limits.py refusal): ``consult`` counts with ``read_only`` only.
    verified = {"read_only": agent.verifies("read_only"),
                "collab": agent.verifies("consult") and agent.verifies("read_only")} if agent is not None else {}
    question_mode = gates.LIVE if live_questions else gates.NONE
    if offer is None:
        return HarnessCapabilities(question_mode=question_mode, retry=RETRY, **verified)
    images = offer.image and not agent.drops_images
    return HarnessCapabilities(
        question_mode=question_mode, retry=RETRY, image_bytes=MAX_IMAGE_BYTES if images else 0, steering=offer.steering,
        native_fork=offer.fork, system_instructions=offer.system_prompt, system_refresh=REFRESH if offer.system_prompt else "",
        **verified)


def path(ctx, agent):
    return Path(ctx.state_dir) / OFFERS / f"{agent.name}.json"


def save(ctx, agent, offer) -> None:
    """Keep ``offer`` as the agent's (with the command that made it); a failure to write leaves the older one."""
    try:
        write_json(path(ctx, agent), {"command": list(agent.command), "offer": offer.as_dict(), "updated_at": time.time()})
    except (OSError, ValueError, TypeError):
        pass


def saved(ctx, agent):
    """The offer the agent made last, None when none was kept or it was its command's before the command changed."""
    state = getattr(ctx, "state_dir", None)
    if state is None or agent is None:
        return None
    try:
        row = read_json(path(ctx, agent))
    except (OSError, ValueError):
        return None
    if not isinstance(row, dict) or row.get("command") != list(agent.command):
        return None
    return Offer.from_dict(row.get("offer"))
