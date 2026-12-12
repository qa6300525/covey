"""轮次来源 (docs/architecture.md 多参与者协作): what started a turn, as a field only the Bridge writes, so no reader guesses it
from a message id or a sender, and what a turn of each source may do to the owner's things.

A job without ``turn_source`` (every job before this field, and every one this release makes) is ``LEGACY``: each reader goes
on as before (the message id's prefix, the sender, the topic's role), so nothing a job does changes. A job with one carries
``{"v": 1, "kind": …, "asserted_by": …, "recorded_by": "bridge", "origin": {…}, "collab": …, "ask": …}`` (``make``) in its record,
its queued file and its handoff's extras; a model's tool argument never sets it.

- ``behavior``: one row of ``BEHAVIOR`` a kind (owner's words or not, may answer a waiting question, may go in as a 补充, held to
  reading, is its topic's own delivery, may draft a 代发, may take the owner's next top-level message that does not quote
  it): every consumer asks it, none reads the kind itself. A kind this release does not know, or a malformed field, gets
  ``NOTHING``.
- ``refusal``: why this release does not run a job ('' when it does). Outside ``RUNS`` (a newer release's kind, a newer
  version, a malformed field) it never runs, whatever the switch: app/turns/job_dispatch.py and
  app/turns/worker.py record it cancelled and never started instead of running its text as the owner's message. A kind in
  ``RUNS`` that ``SWITCHED`` lists runs only with COVEY_COLLAB=1, and only on a Harness that declares ``NEEDS`` of it
  (core/harness.py HarnessCapabilities ``consult``, read through core/gates.py ``has``).
- ``provenance``: who said it (``asserted_by``) and who wrote it down (``recorded_by``), two fields, never one; the level is the
  Bridge's, from where the words came in: ``owner`` only with an origin it took in (a message id, a question token).
- The readers ``level``, ``origin``, ``via`` and ``downstream`` say of any job, stamped or LEGACY, whose words it carries, where
  they came from, through what, and which running jobs came of one owner's message.

Readers first (WAVE12 W1-0), writers after (W1-B): the five kinds of the hands-on and continuations (``relay``,
``lead``, ``wake``, ``answer``, ``answer_for``; each its row of ``BEHAVIOR``) and the optional ``via`` are run and read since
W1-0, which stamped none of them; from W1-B the Bridge stamps them through ``stamp`` (the butler's and a lead's hands-on,
the continuations of answers; ``wake`` is W1-A's). A job stamped so still runs as its row says after a rollback to W1-0,
where an older release cancels it: W1-0's release is the rollback floor.

Standard library and core only: cards, the MCP server and an extension's isolated interpreter may read it.
"""
from __future__ import annotations

import dataclasses
from collections.abc import Mapping

from covey.core import gates
from covey.core.channel_ids import DIRECT_MESSAGE_PREFIXES, is_owner_direct_message_id
from covey.core.process_env import env_flag

SWITCH = "COVEY_COLLAB"  # Default on; 0/off/false/no kept for legacy tests only.
FIELD = "turn_source"
VERSION = 1  # The field's version this release reads: a higher one is a newer release's and is not run.

LEGACY = "legacy"  # What ``kind`` says of a job without the field: as before.
OWNER = "owner"  # The owner's own message, stamped (no release stamps it yet: the owner's messages are LEGACY).
ASK = "collab_ask"  # 协作咨询: one participant asks another, which answers in its own session, held to reading.
REPLY = "collab_reply"  # 协作答复续接: the integrator's turn that goes on once the answers are in; its own delivery.
HANDOVER = "handover"  # A butler turn for an owner's request a topic could not do (开专项, 停别的话题, 收进专项).
RELAY = "relay"  # 管家转交: the butler hands the owner's request on to a topic (topic_start/send/fork, project_send).
LEAD = "lead"  # 负责人派活: a project's lead hands work to one of its topics.
WAKE = "wake"  # 叫醒负责人: the Bridge wakes a project's lead (app/project/project_loop.py).
ANSWER = "answer"  # 用户作答续接: the continuation of the owner's own answer (or of the butler's, carrying his message).
ANSWER_FOR = "answer_for"  # 负责人替答续接: the continuation of an answer a lead gave for him (project_answer).
SCHEDULE = "schedule"  # 周期任务: the Bridge starts a turn of the butler or a topic at a time the owner set (app/panels/schedules.py).
BRIDGE_WAKE = "bridge_wake"  # Bridge 叫醒: the Bridge wakes a topic (到点回来看, 条件回看, 长命令), distinct from a lead's WAKE.
COUNCIL_SYNTH = "council_synth"  # Multi-model council synthesis turn: machine-assembled prompt, not the owner's words.
MALFORMED = "?"  # A field that is not an object, or whose kind is not a string.
KINDS = frozenset({OWNER, ASK, REPLY, HANDOVER, RELAY, LEAD, WAKE, ANSWER, ANSWER_FOR, SCHEDULE, BRIDGE_WAKE, COUNCIL_SYNTH})
# The kinds this release runs, LEGACY aside. A package that runs another adds it here: ``handover`` since 话题转交管家
# (app/butler/butler_asks.py) queues such a turn of the butler's; the two of 协作 since app/collab/collab_flow.py queues them (with the
# switch, on a Harness that declares NEEDS: its consumers ask ``behavior``). The five of the hands-on and continuations run
# from W1-0, before any release stamps them (readers first: a rollback to this release still runs what the next one stamped).
# ``schedule`` since 周期任务 (app/panels/schedules.py) queues such turns; ``bridge_wake`` since Bridge-initiated topic wakes
# (到点回来看, 条件回看, 长命令) share one formal source. A release before either does not run one (never taking it for the owner's words).
RUNS = frozenset({OWNER, HANDOVER, ASK, REPLY, RELAY, LEAD, WAKE, ANSWER, ANSWER_FOR, SCHEDULE, BRIDGE_WAKE, COUNCIL_SYNTH})
SWITCHED = frozenset({ASK, REPLY})  # Run only with SWITCH on.
# HarnessCapabilities fields each kind needs: an ask runs in a fork of its helper's session held to CONSULT
# (app/collab/collab_channel.py; with no session to fork, from the helper's record). A continuation is the integrator's own turn in
# its own session, which every Harness runs (T1142: an Antigravity topic integrates too); a release before it asked
# ``collab`` of the integrator as well and cancels such a continuation unrun, as for any kind it does not run.
NEEDS = {ASK: ("consult",)}  # A 协作 ask's turn is held read-only by the Harness that declares it (core/gates.py CONSULT).

# Who said it or wrote it down (``asserted_by``, ``recorded_by``).
PARTY_OWNER, PARTY_BUTLER, PARTY_LEAD, PARTY_TOPIC, PARTY_BRIDGE = "owner", "butler", "lead", "topic", "bridge"
PARTIES = frozenset({PARTY_OWNER, PARTY_BUTLER, PARTY_LEAD, PARTY_TOPIC, PARTY_BRIDGE})
# The level the Bridge gives a statement: the owner's words it took in itself, or anybody else's (a model's summary,
# a reply, an owner's word carried on without the origin that shows it).
LEVEL_OWNER, LEVEL_AGENT = "owner", "agent"
ORIGIN_KEYS = ("message_id", "question")  # What an origin may point at; ``topic`` and ``chat`` say where.
VIA = "via"  # The field's optional top-level key: what the words came in through (one of VIAS).
VIAS = frozenset({"butler", "lead", "web", "card", "message"})
# The message ids of the owner's own words the Bridge took in, read of a LEGACY job (``level``): Feishu's, the web page's
# (core/web_sync.py PREFIX; app/butler/butler_asks.py DIRECT says the same), and external channels' (m_...).
DIRECT = DIRECT_MESSAGE_PREFIXES

NOT_RUN = "这一轮的来源（{kind}）这个版本不执行，没有按你的消息跑"
SWITCH_OFF = "协作没有打开（COVEY_COLLAB），这一轮没有跑"
NOT_DECLARED = "这个 Harness 没有声明协作要的能力（{names}），这一轮没有跑"


@dataclasses.dataclass(frozen=True)
class Behavior:
    """What a turn of one source may do to the owner's things (docs/architecture.md 轮次来源)."""

    owner_words: bool  # Its text is the owner's: memory and 记一下 are taken from it, a lead's owner turn counts it.
    answers_questions: bool  # It may be the answer to a question waiting in its topic.
    steers: bool  # It may go into a running task of its topic as a 补充.
    read_only: bool  # Held to reading, where its Harness can hold it (core/harness.py TOOL_LIMIT); False: as the job says.
    # Its result is its topic's own: the answer card, the board, the relay, the lead's receipt, a revisit, the library. False
    # (an ask's): nothing of it is in the chat, no task card, no recovery card, no automatic retry; what became of it is
    # its collaboration record's (app/collab/collab_flow.py), which settles it, queues it again or ends it.
    own_delivery: bool
    owner_send: bool  # Its checkpoint's send_as_owner drafts are offered (the owner confirms each on its card).
    # An owner's message at the butler's top level that does not quote it may join it, as a 补充 or into its request while it
    # is queued (app/butler/butler.py supplement, core/track_route.py LiveJob.joins): a turn on his own words there. False for a
    # turn the Bridge started (a handover, a wake-up, an answer a lead gave, a 协作 turn): his next message, sent while it
    # runs or waits to start, is a request of its own unless it quotes that turn's message or card (T957: the owner's
    # unrelated message, sent as the turn of "↪ T818 转给管家" was queued, went into it).
    joinable: bool


AS_BEFORE = Behavior(owner_words=True, answers_questions=True, steers=True, read_only=False, own_delivery=True,
                     owner_send=True, joinable=True)
NOTHING = Behavior(owner_words=False, answers_questions=False, steers=False, read_only=True, own_delivery=False,
                   owner_send=False, joinable=False)
BEHAVIOR = {
    LEGACY: AS_BEFORE,
    OWNER: AS_BEFORE,
    ASK: Behavior(owner_words=False, answers_questions=False, steers=False, read_only=True, own_delivery=False,
                  owner_send=False, joinable=False),
    REPLY: Behavior(owner_words=False, answers_questions=False, steers=False, read_only=False, own_delivery=True,
                    owner_send=True, joinable=False),
    HANDOVER: Behavior(owner_words=True, answers_questions=False, steers=False, read_only=False, own_delivery=True,
                       owner_send=False, joinable=False),
    COUNCIL_SYNTH: Behavior(owner_words=False, answers_questions=False, steers=False, read_only=False, own_delivery=True,
                            owner_send=False, joinable=False),
    # The words of a hand-on are the butler's or the lead's (the owner's own, when there are, are in its origin), so none
    # of them answers a waiting question or is memory's; each is its topic's own delivery.
    RELAY: Behavior(owner_words=False, answers_questions=False, steers=True, read_only=False, own_delivery=True,
                    owner_send=True, joinable=True),
    LEAD: Behavior(owner_words=False, answers_questions=False, steers=True, read_only=False, own_delivery=True,
                   owner_send=True, joinable=True),
    WAKE: Behavior(owner_words=False, answers_questions=False, steers=False, read_only=False, own_delivery=True,
                   owner_send=False, joinable=False),
    ANSWER: Behavior(owner_words=True, answers_questions=True, steers=False, read_only=False, own_delivery=True,
                     owner_send=True, joinable=True),
    ANSWER_FOR: Behavior(owner_words=False, answers_questions=True, steers=False, read_only=False, own_delivery=True,
                         owner_send=False, joinable=False),
    # The words are what the owner wrote when he set the schedule, not his message now: no memory is taken from them, they
    # answer no question and join no message; the turn's result is its topic's (the butler's) as any turn's is, and a
    # 代发 it drafts waits for his confirmation on its card as every one does.
    SCHEDULE: Behavior(owner_words=False, answers_questions=False, steers=False, read_only=False, own_delivery=True,
                       owner_send=True, joinable=False),
    # The Bridge wakes a topic on its own (到点回来看, 条件回看, 长命令): not the owner's words, answers no question,
    # never steers or joins, delivers as the topic's own turn (quiet when unchanged and still watching), drafts no 代发.
    BRIDGE_WAKE: Behavior(owner_words=False, answers_questions=False, steers=False, read_only=False, own_delivery=True,
                          owner_send=False, joinable=False),
}


def enabled() -> bool:
    """协作默认开启（仅在历史测试显式置 0/off 时关闭）。"""
    return env_flag(SWITCH, True)


def of(*items):
    """The ``turn_source`` of the first of ``items`` (jobs, records, mappings) that has one; None when none has (LEGACY).
    An empty value counts as none: the job's declared default is ``{}``."""
    for item in items:
        if item is None:
            continue
        value = item.get(FIELD) if isinstance(item, Mapping) else getattr(item, FIELD, None)
        if value:
            return value
    return None


def kind(*items) -> str:
    """LEGACY without the field, else its kind as written (a string), MALFORMED when it cannot be read."""
    value = of(*items)
    if value is None:
        return LEGACY
    if not isinstance(value, Mapping) or not isinstance(value.get("kind"), str):
        return MALFORMED
    return value["kind"]


def _newer(value) -> bool:
    version = value.get("v", VERSION) if isinstance(value, Mapping) else VERSION
    return not isinstance(version, int) or isinstance(version, bool) or version > VERSION


def behavior(*items) -> Behavior:
    """The row of the first of ``items`` that has a source; AS_BEFORE without one; NOTHING for a kind or version this
    release does not know."""
    value = of(*items)
    if value is not None and _newer(value):
        return NOTHING
    return BEHAVIOR.get(kind(*items), NOTHING)


def refusal(*items, capabilities=None, runs=RUNS) -> str:
    """Why this release does not run the job of ``items`` ('' when it does): see the module docstring. ``capabilities``:
    the Harness's (core/harness.py HarnessCapabilities), for a kind that NEEDS some. ``runs``: the kinds run (a test, or a
    later package, passes more)."""
    found, value = kind(*items), of(*items)
    if found == LEGACY:
        return ""
    if found not in runs or found not in KINDS or _newer(value):
        return NOT_RUN.format(kind=found)
    if found in SWITCHED and not enabled():
        return SWITCH_OFF
    missing = [name for name in NEEDS.get(found, ()) if not gates.has(capabilities, name)]
    return NOT_DECLARED.format(names="、".join(missing)) if missing else ""


def origin_of(origin) -> dict:
    """The parts of ``origin`` kept (``ORIGIN_KEYS``, ``topic``, ``chat``), as strings; {} for none."""
    if not isinstance(origin, Mapping):
        return {}
    return {key: str(origin[key]) for key in (*ORIGIN_KEYS, "topic", "chat") if origin.get(key)}


def provenance(asserted_by, recorded_by, origin=None) -> dict:
    """{asserted_by, recorded_by, origin, level}: ``level`` is LEVEL_OWNER only when the owner said it and ``origin`` names
    where the Bridge took it in (``message_id`` or ``question``); anything else is LEVEL_AGENT, so a model writing "用户同意了"
    without the owner's message gains nothing. A party outside PARTIES raises ValueError."""
    if asserted_by not in PARTIES or recorded_by not in PARTIES:
        raise ValueError(f"unknown party: {asserted_by!r} / {recorded_by!r}")
    kept = origin_of(origin)
    level = LEVEL_OWNER if asserted_by == PARTY_OWNER and any(key in kept for key in ORIGIN_KEYS) else LEVEL_AGENT
    return {"asserted_by": asserted_by, "recorded_by": recorded_by, "origin": kept, "level": level}


def make(kind_, *, asserted_by, origin=None, collab="", ask="", via="") -> dict:
    """The field the Bridge writes on a job it makes: ``kind_`` one of KINDS, recorded by the Bridge, with ``collab`` and
    ``ask`` (a collaboration's id and its ask's) when it is one of 协作's, and ``via`` (one of VIAS) when given. A kind outside
    KINDS or a ``via`` outside VIAS raises ValueError."""
    if kind_ not in KINDS:
        raise ValueError(f"unknown turn source: {kind_!r}")
    if via and via not in VIAS:
        raise ValueError(f"unknown via: {via!r}")
    made = {"v": VERSION, "kind": kind_, **provenance(asserted_by, PARTY_BRIDGE, origin)}
    if collab:
        made["collab"] = str(collab)
    if ask:
        made["ask"] = str(ask)
    if via:
        made[VIA] = via
    return made


# Who says it by default, for each kind the Bridge stamps (``stamp``): a hand-on is the butler's unless the owner's message
# is in its origin, a lead's are the lead's, a wake-up the Bridge's, an answer the owner's (the butler's for him carries his
# message), a lead's answer for him the lead's.
STAMP_BY = {RELAY: PARTY_BUTLER, LEAD: PARTY_LEAD, WAKE: PARTY_BRIDGE, ANSWER: PARTY_OWNER, ANSWER_FOR: PARTY_LEAD}
# The one switch back (WAVE12 §3.6 风险 1): False and ``stamp`` returns None everywhere, so every job it would have stamped
# is LEGACY again, as before W1-B. A code change, not a setting: no environment variable is read for it.
STAMPING = True


def stamp(kind_, *, asserted_by="", origin=None, via="") -> dict | None:
    """The field a job of the hands-on and continuations (``STAMP_BY``'s kinds) is queued with: ``make`` of ``kind_``,
    ``asserted_by`` its STAMP_BY party unless given (a relay that carries the owner's message: PARTY_OWNER with his
    ``origin.message_id``), ``via`` one of VIAS. None (the job goes LEGACY, as before) when STAMPING is off. A kind outside
    STAMP_BY, a party outside PARTIES or a ``via`` outside VIAS raises ValueError, as ``make`` does."""
    if kind_ not in STAMP_BY:
        raise ValueError(f"not a stamped turn source: {kind_!r}")
    if not STAMPING:
        return None
    return make(kind_, asserted_by=asserted_by or STAMP_BY[kind_], origin=origin, via=via)


def _known(*items):
    """The field of ``items`` when this release reads it (a mapping of a kind in KINDS, of no newer version); else None."""
    value = of(*items)
    if value is None or not isinstance(value, Mapping) or _newer(value) or kind(*items) not in KINDS:
        return None
    return value


def _message_id(*items) -> str:
    """The message id of the first of ``items`` that has one ('' for none)."""
    for item in items:
        value = item.get("message_id") if isinstance(item, Mapping) else getattr(item, "message_id", None)
        if value:
            return str(value)
    return ""


def level(*items) -> str:
    """LEVEL_OWNER or LEVEL_AGENT: whose words the job of ``items`` carries, as the Bridge knows it. A LEGACY job's are the
    owner's when its message id is one of his own the Bridge took in (``DIRECT``: Feishu's, the web page's); a stamped job's
    by ``provenance`` of its fields (the owner said it, with an origin the Bridge took in); a field this release does not
    read (a newer kind or version, a malformed one) is LEVEL_AGENT. Who the sender is (app/access.py) is not read here:
    app/questions/provenance.py owner_said adds it."""
    value = of(*items)
    if value is None:
        return LEVEL_OWNER if is_owner_direct_message_id(_message_id(*items)) else LEVEL_AGENT
    value = _known(*items)
    if value is None:
        return LEVEL_AGENT
    asserted, recorded = value.get("asserted_by"), value.get("recorded_by")
    if asserted not in PARTIES or recorded not in PARTIES:
        return LEVEL_AGENT
    return provenance(asserted, recorded, value.get("origin"))["level"]


def origin(*items) -> dict:
    """The origin the field of ``items`` names (``origin_of``); {} for a LEGACY job or a field this release does not read."""
    value = _known(*items)
    return origin_of(value.get("origin")) if value is not None else {}


def via(*items) -> str:
    """What the words of the job of ``items`` came in through (one of VIAS); '' when its field says none or is not read."""
    value = _known(*items)
    found = value.get(VIA) if value is not None else ""
    return found if isinstance(found, str) and found in VIAS else ""


def downstream(state_dir, message_id) -> list:
    """The running jobs (core/statuses.py RUNNING) whose field's origin names ``message_id``, newest first: the jobs one
    message of the owner's led to, for an edit or a recall of it to reach. [] for no message id."""
    message_id = str(message_id or "")
    if not message_id:
        return []
    from covey.core.jobs import select_job_records
    from covey.core.statuses import RUNNING

    return select_job_records(state_dir, lambda record: origin(record).get("message_id") == message_id,
                              status=frozenset(RUNNING))


def finished_downstream(state_dir, message_id) -> list:
    """The jobs that already ended (core/statuses.py TERMINAL) whose field's origin names ``message_id``, newest first: what
    ``downstream`` no longer lists, for the line a recall or an edit of the message says in their topics."""
    message_id = str(message_id or "")
    if not message_id:
        return []
    from covey.core.jobs import select_job_records
    from covey.core.statuses import TERMINAL

    return select_job_records(state_dir, lambda record: origin(record).get("message_id") == message_id,
                              status=frozenset(TERMINAL))
