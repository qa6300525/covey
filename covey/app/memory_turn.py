"""What a turn reads of the owner's memory (COVEY_MEMORY=1, core/memory.py, docs/butler.md 记忆), for app/runs.py: ``block`` is
the one block that stands in for the principles', the knowledge entries' and the project memory's own (a new session's rules and
a resumed session's reminder carry it whole every turn), ``record`` writes the numbers of the entries a turn carried into its
job record (``memory_ids``), ``fix_rule`` whether the turn's rules tell the model it may write ``memory`` and ``memory_void`` into
its checkpoint (app/memory_collect.py reads them once the turn has ended).

Who reads what is as it was: a 代答 topic nothing; the owner's 全局 entries only on the owner's own turn (``owner_turn()``), the
workspace's on any; the project's lines in an ordinary topic of a project; the topic's own always. A line from a topic with
redaction on is only read by one with it on (a setting that cannot be read counts as off here). The project's lines come with
what its parts left out, the lines voided since the topic's previous turn and the version (app/project_context.py
memory_view, the read the lead's pack and the web page take too). Nothing is written but ``memory_ids``; nothing raises into
the turn."""
from __future__ import annotations

from covey.app import knowledge_turn, project_context
from covey.app.prompts import memory_block
from covey.core import knowledge, memory, principles, topic_memory, turn_source
from covey.core.butler import is_butler_topic
from covey.core.butler_opened import handed_on
from covey.core.jobs import job_key, upsert_job_record
from covey.core.topics import proxy_topic

WORDS = ("以后", "每次", "别再", "不要再", "记住", "再也不要", "从现在起")  # The owner's words that start a correction.
SAVED_WORDS = ("记一下", "记住", "记下来")  # COVEY_KNOWLEDGE's own (app/knowledge_collect.py): it takes those.


def active(ctx) -> bool:
    return memory.enabled() and not proxy_topic(ctx)


def redacted(ctx, topic_id) -> bool:
    """Whether the topic has redaction on; off when it cannot be read (the lines that need it are then left out)."""
    return project_context.marked(ctx.state_dir, topic_id)


def gather(ctx, job, owner_turn) -> list:
    topic_id = getattr(job, "topic_id", "") or ctx.topic_id
    owner = owner_turn()
    state = ctx.state_dir
    mine, space = principles.for_turn(state, ctx.workspace_name)
    entries = knowledge.for_turn(state, ctx.workspace_name) if knowledge.enabled() else ((), ())
    project_id, rows = project_context.memory_rows(ctx, job)
    return memory.items(principles=(mine if owner else [], space), entries=(entries[0] if owner else [], entries[1]),
                        project=rows, topic=topic_memory.live(state, topic_id), project_id=project_id,
                        redacted=redacted(ctx, topic_id))


def build(ctx, job, owner_turn) -> tuple[list, int]:
    return memory.select(gather(ctx, job, owner_turn))


def block_with_items(ctx, job, *, owner_turn, delta=None, rules=True) -> tuple[str, list | None]:
    """Build the memory block AND return the selected ``kept`` items so ``record()`` avoids a second disk scan."""
    try:
        if not active(ctx):
            return "", None
        kept, left = build(ctx, job, owner_turn)
        topic_id = getattr(job, "topic_id", "") or ctx.topic_id
        view = project_context.memory_view(ctx, job, redacted=redacted(ctx, topic_id))
        shown = kept
        removed = []
        if delta is not None:
            shown = [item for item in kept if delta.changed("memory:" + str(item["n"]), item)]
            removed = delta.removed("memory:")
        text = memory_block(shown, left, view, rules=rules)
        if removed:
            text += "\n已移出当前记忆，勿继续套用：" + "、".join(removed)
        return text.strip(), kept
    except (OSError, ValueError):  # the turn goes on without it
        return "", None


def block(ctx, job, *, owner_turn) -> str:
    """The memory block of ``job``'s turn; '' with COVEY_MEMORY off, for a 代答 topic, or with nothing to say."""
    return block_with_items(ctx, job, owner_turn=owner_turn)[0]


def record(ctx, job, owner_turn, log=None, *, kept: list | None = None) -> None:
    """Write the numbers of the entries the turn's rules carry into its job record (``memory_ids``: [{n, ref, scope, by}])."""
    try:
        if not active(ctx):
            return
        items = kept if kept is not None else build(ctx, job, owner_turn)[0]
        upsert_job_record(ctx.state_dir, job_key(job.message_id, job.job_id), memory_ids=memory.ids_of(items))
    except Exception as exc:  # noqa: BLE001 - the record is a convenience for the correction after the turn
        if log is not None:
            log(f"memory ids not recorded: {type(exc).__name__}")


def triggered(text, *, knowledge_takes=False) -> bool:
    """Whether the owner's words of the turn hold one of ``WORDS``; ``knowledge_takes``: COVEY_KNOWLEDGE's 记住 and the like
    are its own (the entry goes there, once)."""
    text = str(text or "")
    return any(word in text for word in WORDS if not (knowledge_takes and word in SAVED_WORDS))


def fix_rule(ctx, job, owner_turn) -> bool:
    """Whether the rules of this turn carry the memory correction rule: memory on, the owner's own turn in a topic (not the
    butler's, which has its tools; not one the butler handed on), and their words hold one of ``WORDS``."""
    try:
        if not active(ctx) or not owner_turn() or handed_on(getattr(job, "message_id", "")):
            return False
        if not turn_source.behavior(job).owner_words:
            return False  # A 协作 turn's words are not the owner's (core/turn_source.py): nothing of them is his to correct.
        if is_butler_topic(getattr(job, "topic_id", "") or ctx.topic_id, getattr(job, "chat_id", "")):
            return False
        takes = knowledge_turn.remembers(ctx, job, owner_turn=owner_turn)
        return triggered(getattr(job, "user_text", ""), knowledge_takes=takes)
    except (OSError, ValueError):
        return False
