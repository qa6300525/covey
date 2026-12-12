"""Whether a question card goes back to the model once before the owner sees it (问题卡退回): a card of small, undoable
choices that misses something one can tell is missing, or a new session's card that asks about a plan the owner asked
for while its reply has not given one. The rules have said both for long (core/checkpoint.py ASK_TIERS, PLAN_TIERS);
saying them a fourth time did not make them kept, so the card is checked here and the turn told once what to fix.

- A card with any question of the five high-risk kinds, or one the owner said he decides (core/ask_kinds.py ``is_high_risk``,
  ``owner_asked``), always goes as it is: those are his whatever their wording.
- ``check``: the ``Bounce`` of a card, None when it goes as it is. Only single choices of kind ``other`` with options are
  looked at (a ``blocked`` one says what is missing, not a choice; a multiple choice may well have no one pick). A
  recommended option is ``"recommended": true`` or the 推荐 mark in its label (core/look.py ``is_recommended``, the
  same as 忙碌托管's pick). One whose description says nothing of what not taking it costs (blank, a few characters,
  or no phrase of a consequence: ``CONSEQUENCE``) is ``COST``. A choice with no recommended option, or several, is
  another matter than a cost left out and is not sent back for one: a Harness's own form (an elicitation's enum) has
  none to mark, and which the turn would pick cannot be told from it. A card asked in a new session's turn
  (``first_turn``) when the request asks for a plan in so many words (``PLAN_ASKED``, not one saying the plan is
  settled, the change a small one or the plan attached: ``PLAN_SKIPPED``) while the reply gives none (``plan_given``)
  is ``PLAN``.
- ``Bounce.prompt``: what the turn is told; ``Bounce.note``: the line on the task card.

How long a reply is says nothing of whether it has a plan: a short one may say all four parts, the same sentence fifty
times says none. So the reply is read for the parts, not counted.

Callers keep it to once a turn (app/turns/runs.py for a checkpoint's card, app/questions/native_questions.py for a native
question, app/project/project_tools.py ``project_ask``) and record what they did; a card that comes back unchanged goes
to the owner as it is.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from covey.core import ask_kinds
from covey.core.look import is_recommended, strip_recommended
from covey.core.reply_check import strip_code

PLAN, COST = "plan", "cost"  # In the order a Bounce has them.
FIELD = "question_bounce"  # A job record's (and a job's): {"reasons": [PLAN, COST], "how": what came of it}.
CHECKPOINT, LEAD, NATIVE = "checkpoint", "lead", "native"  # How a card was asked (``Bounce.prompt``).
COST_MIN_CHARS = 6  # A description shorter than this, blanks left out, says no cost.
LABELS_SHOWN = 3
# Phrases of a consequence or a reason: a description with none of them only says what the option does. Broad on purpose
# (a card that goes back for nothing costs a turn a rewrite, one that should have gone back costs the owner only a vaguer
# card), but never a lone character: 会 is in 会话 and 省 in 省份, so they let through a description that says no cost.
CONSEQUENCE = re.compile(
    r"否则|不然|不选|不做|不改|不补|不修|不动|不先|不等|不开|不加|不用|不同意|若不|若是|如果|要是|的话|一旦|代价|风险|成本"
    r"|坏处|缺点|好处|导致|容易|返工|白费|白做|浪费|麻烦|损失|丢失|丢掉|失去|错过|来不及|耽误|推迟|延后|延误|拖慢|拖到|拖延"
    r"|多等|多花|多跑|多做|多改|多一|晚一|晚两|无法|不能|没法|停在|卡在|还要|还得|只能|影响|一直|仍然|仍会|照旧|依然|避免"
    r"|防止|免得|以免|省掉|省下|省去|节省|能省|保住|会让|会导致|会多|会少|会慢|会丢|会卡|会漏|会被|会出|就会|将会|才能")
# A request that asks for a plan in so many words, and one that says no plan is wanted: it is settled, the change is a
# small one, or the plan comes with the request.
PLAN_ASKED = re.compile(
    r"(?:给|出|要|写|拿|提|整理|想|做(?=个|一个|一版|一份|一套))(?:我|一下|出)?(?:个|一个|一版|一份|几个|两个|一套)?"
    r"[^，。；;？?！!\n]{0,12}?(?:方案|提案|设计稿|规划|选型)"
    r"|(?:方案|提案)(?:呢|是什么|有哪些)|什么方案|怎么做|怎么改|如何做|如何改|改进建议|给.{0,6}建议|设计一下|规划一下|出.{0,4}思路")
PLAN_SKIPPED = re.compile(
    r"方案(?:已经|已)?(?:定了|定好|敲定|拍板|确认|确定)|(?:定了|定好|拍板|确认|已定)的?方案|(?:按|照|就按|就照)(?:这个|这套|这版"
    r"|上面的?|之前的?|已定的?|定好的|附件的?|你的|我的)?方案|不用(?:出|给|写|做)?方案|方案(?:见|在)附件|附(?:上|了)方案"
    r"|只改|只修|小改|微调|顺手改|直接改|直接修")
# A plan's four parts (core/checkpoint.py PLAN_TIERS: 推荐做法、依据、代价和风险、备选), and a reply that says where the
# plan was written; a reply with PLAN_PARTS_MIN of the parts has given one, however short.
PLAN_PARTS = (re.compile(r"推荐|建议|我(?:打算|准备|倾向)|做法是"), re.compile(r"依据|因为|原因|理由|由于|根据|实测|查到"),
              re.compile(r"代价|风险|成本|副作用|缺点|坏处|取舍|影响"), re.compile(r"备选|另一种|另一个|或者|也可以|替代|退一步"))
PLAN_PARTS_MIN = 3
PLAN_ATTACHED = re.compile(r"方案(?:已经|已)?(?:写|放|整理|记)(?:在|进|到|成)|(?:完整|详细)方案(?:见|在)|方案(?:文件|文档)")


@dataclass(frozen=True)
class Bounce:
    """Why a card goes back (``PLAN``, ``COST``, in that order) and the recommended options without a cost (their labels)."""

    reasons: tuple[str, ...]
    labels: tuple[str, ...] = ()

    def prompt(self, to: str = CHECKPOINT) -> str:
        """What the turn is told: ``to`` says how it asked (CHECKPOINT, a topic's checkpoint; LEAD, a project's lead's
        project_ask; NATIVE, the Harness's own question tool, refused in the turn)."""
        fix = []
        if PLAN in self.reasons:
            fix.append("用户要的是方案，这一轮的回复还没给：先在回复里写出方案（推荐做法、依据、代价和风险、备选），"
                       f"缺的信息按合理假设写并标明；只把{ask_kinds.SHORT}和错了代价高的路线留给他定，其余按推荐写进方案。")
        if COST in self.reasons:
            shown = "、".join(f"“{label}”" for label in self.labels[:LABELS_SHOWN])
            more = f"等 {len(self.labels)} 个" if len(self.labels) > LABELS_SHOWN else ""
            fix.append(f"推荐项{shown}{more}的 description 没写不选它的代价：补一句不选它会怎样；"
                       "能撤回的小事直接按推荐做，从问题里拿掉。")
        where = {LEAD: "改好后重新调用 project_ask。",
                 NATIVE: ("先把方案写进这一轮的回复，再用同一个提问工具问。" if PLAN in self.reasons
                          else "改好后用同一个提问工具重新问，回复不用重写。"),
                 CHECKPOINT: "改好后更新检查点 questions，再把这一轮的最终回复完整写一遍：它会替换刚才那条发给用户。"}[to]
        return "[Bridge 退回问题卡] 这张问题卡还没发给用户。" + "".join(fix) + where

    @property
    def note(self) -> str:
        """The task card's line while the turn fixes it."""
        why = "、".join(("没给方案" if reason == PLAN else "推荐项没写不选的代价") for reason in self.reasons)
        return f"问题卡先退回补齐一次（{why}），补好再发给你"


def missing_cost(question: Mapping) -> str:
    """The label of ``question``'s recommended option when it is a single choice with exactly one, whose description says
    no cost, else ''."""
    if question.get("multiple") is True or question.get("multiSelect") is True:
        return ""
    options = question.get("options") if isinstance(question.get("options"), (list, tuple)) else ()
    recommended = [option for option in options if is_recommended(option)]
    if len(recommended) != 1:
        return ""
    words = str(recommended[0].get("description") or "")
    if len("".join(words.split())) >= COST_MIN_CHARS and CONSEQUENCE.search(words):
        return ""
    label = str(recommended[0].get("label") or "")
    return strip_recommended(label).strip() or label


def plan_asked(request: str) -> bool:
    """Whether ``request`` asks for a plan in so many words and does not say it is settled, small or attached."""
    words = str(request or "")
    return bool(PLAN_ASKED.search(words)) and not PLAN_SKIPPED.search(words)


def plan_given(reply: str) -> bool:
    """Whether ``reply`` (fenced code left out) gives a plan: PLAN_PARTS_MIN of its parts, or where it was written."""
    prose = strip_code(str(reply or ""))
    return bool(PLAN_ATTACHED.search(prose)) or sum(bool(part.search(prose)) for part in PLAN_PARTS) >= PLAN_PARTS_MIN


def check(questions, *, reply: str = "", request: str = "", first_turn: bool = False) -> Bounce | None:
    """The Bounce of the card ``questions`` (dicts as a checkpoint or a native question has them), None when it goes as it is."""
    items = [question for question in questions or () if isinstance(question, Mapping)]
    if not items or any(ask_kinds.is_high_risk(question) or ask_kinds.question_kind(question) == "owner_asked"
                        for question in items):
        return None
    choices = [question for question in items if ask_kinds.question_kind(question) == ask_kinds.OTHER]
    if not choices:
        return None
    labels = tuple(label for label in map(missing_cost, choices) if label)
    reasons = tuple(reason for reason, hit in ((PLAN, first_turn and plan_asked(request) and not plan_given(reply)),
                                               (COST, labels)) if hit)
    return Bounce(reasons, labels) if reasons else None
