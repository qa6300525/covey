"""The Harness backends the unified bot routes, in one table.

A new backend is added here first; the per-backend sets used for routing,
reply validation and question proofs are derived from this table.
"""

from __future__ import annotations

from dataclasses import dataclass

from covey.core.extensions import ExtensionError, manifests

# core/gates.py QUESTION_MODES (a test holds them the same), not imported: an extension's isolated interpreter imports this
# module, and imports only the core modules its own list names (docs/architecture.md 扩展).
NONE, LIVE, PAUSED = "none", "live", "paused"
QUESTION_MODES = (NONE, LIVE, PAUSED)


@dataclass(frozen=True)
class RosterEntry:
    module: str  # Defines <ID>_SPEC and registers the backend.
    store: str  # Session store class, in store_module.
    store_module: str = ""  # The module defining the store class; "" is ``module``.
    # Its native questions, for the readers that have only its name (core/gates.py QUESTION_MODES): "live" keeps the turn
    # open while one waits for its answer, "paused" interrupts the turn and resumes it with the answer, "none" asks
    # through the checkpoint. Its backend's capabilities say the same (HarnessCapabilities.question_mode, a test holds it).
    question_mode: str = NONE
    after: str = ""  # An extension's place in NAMES: right after this Harness (the card lists keep that order); "" appends.
    # Its turns can run on a device (core/devices.py, docs/configuration.md 多设备): the backend starts its process with
    # core/process.py spawn_process given the turn's context and keeps nothing of the turn in a path of this machine.
    # devices.json may declare only these (core/devices.py harness_names).
    devices: bool = False
    # Its place in the order a butler (and a project's lead) whose settings name no Harness runs on: the first enabled one
    # of that order that takes the Bridge's tools (app/butler_harness.py default_name); 0 after the ranked ones, in NAMES'
    # order (``BUTLER_ORDER``).
    butler_rank: int = 0
    # The names question_mode replaced (2026-12, T1217), still taken from a manifest and read for one release: either
    # one true sets question_mode ("live", "paused"), and each is read back from it.
    live_questions: bool = False
    paused_questions: bool = False
    title: str = ""  # Optional readable Harness display title for catalog views and synthesized provider notes.
    own_access: str = ""  # Optional access description for the Harness's synthesized built-in provider.

    def __post_init__(self):
        mode = self.question_mode
        if mode == NONE and (self.live_questions or self.paused_questions):
            mode = LIVE if self.live_questions else PAUSED
        if mode not in QUESTION_MODES:
            raise ValueError(f"RosterEntry: no such question_mode {mode!r}")
        object.__setattr__(self, "question_mode", mode)
        object.__setattr__(self, "live_questions", mode == LIVE)
        object.__setattr__(self, "paused_questions", mode == PAUSED)


CORE_HARNESSES = {
    "codex": RosterEntry("covey.backends.codex.bridge", "CodexSessionStore",
                         "covey.backends.codex.sessions", question_mode=PAUSED, devices=True, butler_rank=2),
    "claude": RosterEntry("covey.backends.claude.bridge", "ClaudeSessionStore",
                          "covey.backends.claude.sessions", question_mode=LIVE, devices=True, butler_rank=1),
    # DeepSeek Harness, on Acme's Anthropic Messages models (Acme's Responses models are a Codex provider). Not on a
    # device: its gateway's personal key would have to go there, and its route patch and DSH_HOME are paths here.
    "dsh": RosterEntry("covey.backends.dsh.bridge", "DshSessionStore"),
    # Antigravity (Google's agy), on the models of its own Google sign-in; questions go through the checkpoint. On a
    # device with the device's own sign-in, and no supplement into a running turn there (backends/agy/bridge.py).
    "agy": RosterEntry("covey.backends.agy.bridge", "AntigravitySessionStore", "covey.backends.agy.sessions",
                        devices=True, butler_rank=3),
    # Any coding agent that speaks ACP (Agent Client Protocol, JSON-RPC over stdio: Cursor CLI, Gemini CLI, Qwen Code ...),
    # each a provider of it from harnesses.json's acp_agents (core/acp_agents.py). Off until one is configured: with none,
    # the Bridge does not start it (app/harnesses.py enabled_names). Not on a device (its program is a path here); live
    # questions (elicitation/create forms and question_requests) keep the turn open when asked; no butler or lead on it
    # (backends/acp/bridge.py).
    "acp": RosterEntry("covey.backends.acp.bridge", "AcpSessionStore", question_mode=LIVE),
}
# A Harness is the agent program; where its models come from is a provider (core/providers.py), never a
# Harness of its own. Removed Harnesses by ID, with the name their topics showed. Old topics, jobs and
# saved results keep naming them; app/unified.py refuses to route those topics, and
# any other ID no Harness here has.
CORE_RETIRED = {
    "neeko": "Neeko",  # The OpenCode-based Neeko.
    # Acme wrappers, replaced by direct personal-SK access (Codex and dsh).
    "codex-w": "Codex-W",
    "claude-w": "Claude-W",
    # Neeko CLI v3 over the Codex protocol; Neeko is no longer maintained.
    "neeko-next": "Neeko Next",
    # Claude Code on 豆包工作, a Harness, then a provider until it was removed.
    "doubao": "豆包",
    # Kiro, retired.
    "kiro": "Kiro",
    # Pi (pi --mode rpc on the Codex login or a gateway's GPT models), retired: Codex runs the same models.
    "pi": "Pi",
}


def merged(core: dict, core_retired: dict, found) -> tuple[dict, dict]:
    """(HARNESSES, RETIRED) of the core tables and the enabled extensions' manifests (core/extensions.py), the core
    first and every order kept. A name the core or another extension already has raises ExtensionError."""
    harnesses, retired = dict(core), dict(core_retired)
    owners = dict.fromkeys(harnesses, "the core") | dict.fromkeys(retired, "the core")
    for extension in found:
        for name in [*extension.harnesses, *extension.retired_harnesses]:
            if name in owners:
                raise ExtensionError(extension.package, f"Harness name {name!r} is already used by {owners[name]}")
            owners[name] = extension.package
        for name, fields in extension.harnesses.items():
            try:
                entry = RosterEntry(**fields)
            except ValueError as exc:
                raise ExtensionError(extension.package, f"HARNESSES[{name!r}]: {exc}") from exc
            if entry.after in harnesses:
                items = list(harnesses.items())
                at = [key for key, _ in items].index(entry.after) + 1
                harnesses = dict(items[:at] + [(name, entry)] + items[at:])
            else:
                harnesses[name] = entry
        retired.update(extension.retired_harnesses)
    return harnesses, retired


HARNESSES, RETIRED = merged(CORE_HARNESSES, CORE_RETIRED, manifests())
NAMES = tuple(HARNESSES)  # The first one is the default route.
LIVE_QUESTIONS = frozenset(name for name, h in HARNESSES.items() if h.question_mode == LIVE)
PAUSED_QUESTIONS = frozenset(name for name, h in HARNESSES.items() if h.question_mode == PAUSED)
DEVICE_HARNESSES = tuple(name for name, h in HARNESSES.items() if h.devices)  # In NAMES' order.
# The order a butler whose settings name no Harness takes the first enabled one of that can run it (``butler_rank``).
BUTLER_ORDER = (*sorted((name for name, h in HARNESSES.items() if h.butler_rank > 0), key=lambda name: HARNESSES[name].butler_rank),
                *(name for name, h in HARNESSES.items() if h.butler_rank <= 0))
