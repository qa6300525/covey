"""The rules a turn carries, layer by layer, for the web's 工作空间 page (data contract v57, the ``home_files`` item's
``roles``): the butler's and the lead's own rules (read only, as the release has them) with what the owner added to them
(core/role_rules.py: the text, its sha, the kept copies), and for the butler, a lead and a topic how many characters each
layer of a turn's rules is: Covey's constraints and checkpoint contract, the home's AGENTS.md, the role's rules, the
owner's addition and the memory's 规矩.

The counts are near, not exact: a turn's own lines (its Harness's notes, the topic's path lines, the memory's search command,
a project's style) are not here, and the owner's words, the recent topics' gists and the notes picked for a turn come on
top. Never raises: a layer that cannot be read is None.
"""
from __future__ import annotations

from types import SimpleNamespace

from covey.app.turns import home_turn
from covey.app.memory import memory_turn
from covey.app.project.project_lead import lead_rules
from covey.app.prompts import butler_rules, constraints, memory_rules_block
from covey.core import memory, role_rules, topic_first
from covey.core.checkpoint import BUTLER_CHECKPOINT_RULE, LEAD_RULE, checkpoint_rules

# The layers' kinds, the page's marks: covey 只读 (Covey's own), home 主目录 (edited above it), role 只读 (the role's, with the
# release), mine 你加的 (edited here), memory 记忆 (edited on the 记忆 page).
COVEY, HOME, ROLE, MINE, MEMORY = "covey", "home", "role", "mine", "memory"
WORDS = {"butler": "管家", "lead": "负责人", "topic": "话题"}
LEFT_OUT = "不含用户这条消息、最近话题要点、这一轮挑的资料和 Harness 自己的说明"


def _chars(make) -> int | None:
    try:
        return len(make())
    except Exception:  # noqa: BLE001 - one layer not read is None, the rest still counted
        return None


def defaults(state_dir) -> dict:
    """{role: its own rules as the release has them, without the owner's addition}: the butler's as Claude Code asks
    (app/prompts.py ``butler_rules``), a lead's in the default style (app/project/project_lead.py ``lead_rules``)."""
    out = {}
    for role, make in (("butler", butler_rules),
                       ("lead", lambda: lead_rules(None, noted=memory_turn.learner_reads(SimpleNamespace(state_dir=state_dir))))):
        try:
            out[role] = make()
        except Exception:  # noqa: BLE001
            out[role] = ""
    return out


def role(state_dir, name: str, default: str) -> dict:
    """One role's block of ``roles``: ``default`` {text, chars} (read only), ``added`` {text, chars, sha, said, head} (``said``:
    what the turn carries for it, the heading and the note with it, 0 with none; ``head``: what it carries on top of the text,
    for the page's count of a draft) and ``history`` the kept copies, newest first, each with its text (they are short: LIMIT
    characters at most)."""
    text = role_rules.read(state_dir, name)
    kept = []
    for row in role_rules.history(state_dir, name):
        try:
            kept.append({**row, "text": role_rules.kept(state_dir, name, row["name"])})
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    return {"default": {"text": default, "chars": len(default)},
            "added": {"text": text, "chars": len(text), "sha": role_rules.sha(text),
                      "said": len(role_rules.block(state_dir, name)) + 1 if text else 0,
                      "head": len(role_rules.HEADS[name] + role_rules.NOTE) + 2},
            "history": kept}


def memory_chars(state_dir, lead=False) -> tuple[int | None, int]:
    """(characters, rules) of the memory's 规矩 a turn carries: the 全局 ones (all a lead reads; a topic adds its project's
    and its own); (0, 0) with COVEY_MEMORY off. The butler's and a lead's 全局 资料 are at their turns' tail, not here."""
    try:
        if not memory.enabled():
            return 0, 0
        rules, left = memory_turn.rules_of(state_dir, owner=True, lead=lead)
        left, cut = memory_turn.titles_of(left)
        text = memory_rules_block(rules, left, cut=cut, lead=lead)
        return len(text), len(rules) + len(left) + cut
    except Exception:  # noqa: BLE001
        return None, 0


def covey_chars(agent: str, who: str) -> tuple[int | None, int | None]:
    """(constraints, checkpoint contract) of ``who``'s turn on the Harness that calls itself ``agent``: the constraints with
    the home's fixed lines (app/turns/home_turn.py RULES), the contract as app/turns/runs.py ``checkpoint_rules`` picks it."""

    def contract():
        if who == "lead":
            return LEAD_RULE
        if who == "butler":
            return BUTLER_CHECKPOINT_RULE
        return checkpoint_rules(topic_first=topic_first.enabled())
    said = _chars(lambda: constraints(agent, lead=who == "lead", butler=who == "butler")
                  + ("" if who == "lead" else "\n" + home_turn.RULES))  # A lead has no repo-map commands (static_block).
    return said, _chars(contract)


def turns(state_dir, blocks: dict, *, agents, own, agent: str, butler_agent: str) -> list[dict]:
    """The butler's, a lead's and a topic's turn, layer by layer: {role, total, layers: [{key, label, kind, chars, note}],
    left_out}. ``agents`` the home's AGENTS.md text (None without one), ``own`` its owner's part (None: no standard part)."""
    out = []
    for who in ("butler", "lead", "topic"):
        said, contract = covey_chars(butler_agent if who == "butler" else agent, who)
        layers = [{"key": "covey", "label": "Covey 底层", "kind": COVEY,
                   "chars": None if said is None or contract is None else said + contract,
                   "note": f"约束 {said} · 执行约定 {contract}" if said is not None and contract is not None else "读不到"}]
        if agents is not None:
            note = (f"标准段 {len(agents) - len(own)} · 自己的约定 {len(own)}" if own is not None else "整份由你维护")
            layers.append({"key": "home", "label": "主目录 AGENTS.md", "kind": HOME, "chars": len(agents),
                           "note": note + "（Harness 启动时自己读）"})
        if who in blocks:
            block = blocks[who]
            layers.append({"key": "role", "label": f"{WORDS[who]}规则（默认）", "kind": ROLE,
                           "chars": block["default"]["chars"], "note": "随 Covey 版本更新"})
            layers.append({"key": "mine", "label": "我的追加", "kind": MINE, "chars": block["added"]["said"],
                           "note": f"正文 {block['added']['chars']} 字" if block["added"]["chars"] else "还没加"})
        chars, count = memory_chars(state_dir, lead=who == "lead")
        layers.append({"key": "memory", "label": "记忆规矩", "kind": MEMORY, "chars": chars,
                       "note": (f"全局 {count} 条" + ("，另加本专项、本话题的" if who == "topic" else "")) if chars is not None else "读不到"})
        total = sum(layer["chars"] or 0 for layer in layers)
        out.append({"role": who, "label": WORDS[who], "total": total, "layers": layers, "left_out": LEFT_OUT})
    return out


def roles(state_dir, *, agents=None, own=None, agent="Claude Code", butler_agent="") -> dict:
    """The ``home_files`` item's ``roles`` (v57): ``limit`` (LIMIT), ``butler`` and ``lead`` (``role``) and ``turns``."""
    found = defaults(state_dir)
    blocks = {name: role(state_dir, name, found.get(name, "")) for name in role_rules.ROLES}
    return {"limit": role_rules.LIMIT, **blocks,
            "turns": turns(state_dir, blocks, agents=agents, own=own, agent=agent, butler_agent=butler_agent or agent)}
