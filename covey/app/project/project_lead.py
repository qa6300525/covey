"""The lead's runs (docs/architecture.md 专项, phase 2, COVEY_PROJECTS=1): what a project's lead topic (the 负责人) reads and
how its session lives. Only a lead topic's turn (core/butler.py ``is_lead``) comes here; with the switch off nothing does.

- ``state_pack``: the project's state read from disk, put in front of every turn: the goal, the members (status, one
  sentence, deliverables), the project's memory and library, the style, the inbox since its last wake-up and the last ten
  decisions. The session is only a cache of it: a new one gets the whole pack, a resumed one the changing parts. The memory
  is in both: with COVEY_MEMORY on the one store's 规矩, 决定 and 资料, named as a member topic's turn names them, in the
  lead's own room (``store_memory``, T908 M5; the lead's topic's own rules carry only 全局, app/memory/memory_turn.py), else read as
  a member topic reads it then (core/memory.py project_view: the same parts, choice, version); a resumed one with what was
  voided since the lead's previous turn, so a delete is gone at the next turn's start.
- ``lead_rules``: the lead's rules in layers (identity, tools, style, the practice layer ``PRACTICE``: how a lead hands
  work out, reports and asks), then what the owner added to them (core/role_rules.py, 我的追加).
- ``settle_session`` (app/turns/worker.py ``_start_turn``): the session is dropped, and the pack sent again, when the topic
  has been idle ``RESET_IDLE`` seconds or the model changed; why, on the turn's record (``session_rebuild_reason``). Context
  compaction is left to each Harness CLI natively, aligned with ordinary topics.
- ``lead_turn`` (app/butler/butler.py ``butler_turn``): the turn's context (its Bridge tools, the turn held to reading on
  whichever Harness it runs: LEAD, ``held``) and message (rules, pack, then the turn's own message).
- The inbox, ``projects/<id>/inbox/<n>.json`` ({id, kind, thread, label, text, at, taken_by}): receipts of what happened since
  the lead last looked (a member topic's turn ended, a question held, the owner spoke in a member topic). ``add_receipt`` writes
  one (the Bridge does, app/project/project_loop.py: a member's turn ended, the owner spoke in a member topic, nothing moved), ``take_receipts`` gives the lead's turn what it has not read:
  at most INBOX_ROWS whole, what to look at first and then the newest; the others that came BACKLOG_SECONDS ago or more are
  taken with them as one digest (``Taken.folded``, a backlog after a pause or failures read in one turn), the rest counted
  for a later turn. Those a turn the owner stopped had taken stay with it (``gives_back``): the next turn is told how many.
  ``settle_receipt`` marks one ``done`` that no turn is to read any more (app/project/triage.py: its question went to the owner).
  A receipt that changes no more (``settled_for_good``) leaves the inbox for ``projects/<id>/inbox-archive/`` once the inbox
  holds more than ARCHIVE_ABOVE (``archive_settled``, app/project/project_loop.py): what a turn took is read from both
  (``taken_by_turn``), a receipt written again by its id is not written twice; the newest KEEP_LIVE stay, and so do the
  kinds others read from the inbox's files (NEVER_ARCHIVED).
- With 协作 on (COVEY_COLLAB=1, docs/projects.md 负责人对照目标跟进) the lead answers for the project's goal: its rules say so
  (``COLLAB_RULES``), and its pack (the consult's ``read_only_pack`` too) shows the 简报 (``brief_block``: the background, once
  in a new session, and the actions a line each, core/project_actions.py), the 目标检查表 and the 协作 gaps not dealt
  with (``checklist_block``, core/project_checklist.py), the memory's lines with their ids and the owner's own words in the
  project (the grounds project_answer names, app/project/triage.py grounds), and the inbox in groups (``inbox_block``: what to look
  at first, the topics' deliveries, the consults' receipts folded). Off, rules and pack are as they were.

Rules 1 and 6 (AGENTS.md): the records are written under their own lock and nothing here sends to Feishu."""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Mapping
from itertools import islice
from pathlib import Path
from types import MappingProxyType

from covey.app.butler import butler_asks
from covey.app.project import project_approvals, project_context
from covey.app.prompts import HANDOFF_EXAMPLE, HANDOFF_FOUR, HANDOFF_PLAIN, project_memory_lines
from covey.app.project.triage_view import pack_block
from covey.core import board_read, butler, collab, deliveries, devices, file_cache, project_actions, project_checklist, project_library, project_memory, projects, revisits, topic_first, triage
from covey.core import memory as core_memory
from covey.core import job_archive, occupancy, role_rules, turn_source
from covey.core.checkpoint import (ASK_SHORT, checked, checkpoint_delivery, delivery_commits, deployed, read_checkpoint, short_commit,
                                   turn_summary)
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT
from covey.core import limits
from covey.core.jobs import (job_file, job_key, newest_turn, owner_stopped, read_job_record, topic_job_records, topic_turns,
                             upsert_job_record)
from covey.core.locks import resource_lock
from covey.core.state import epoch_seconds, read_for_write, read_object, write_json, write_private_text
from covey.core.statuses import ENDED, RUNNING, retry_pending
from covey.core.text import cut, kept_lines, last_line, stamp
from covey.core.topics import topic_file, topic_label, topic_title
from covey.core.turn_words import RESULTS, UNSET_PHASES
from covey.core.channel_ids import DIRECT_MESSAGE_PREFIXES, is_owner_direct_message_id

RESET_IDLE = 24 * 3600  # Idle this long: the cached prompt is long gone, a new session costs no more.
DECISIONS = limits.PROJECT_DECISIONS_IN_PACK  # Entries of the decision log in the pack.
NOTES_KEPT, DECISIONS_KEPT = limits.PROJECT_NOTES_KEPT, limits.PROJECT_DECISIONS_KEPT  # What the record keeps of each list (the memory is core/project_memory.py's).
TEXT = limits.PROJECT_GOAL_ZI  # Characters of one goal, decision or memory entry (a note's copy in the decision log too).
# 字 of one note or finish summary (project_note, project_finish), counted as the lead counts them (core/text.py zi_count):
# the owner gets it whole (app/project/project_loop.py report_out), so one longer is refused, not cut (app/project/project_tools.py text_of strict).
NOTE_TEXT = limits.PROJECT_NOTE_ZI
LINE = limits.PROJECT_LINE_CHARS
RECEIPT_CHARS = limits.PROJECT_RECEIPT_CHARS
INBOX_ROWS = limits.PROJECT_INBOX_ROWS
# Receipts a turn is not given whole that came this long ago or more are folded into a digest it takes with the rest
# (``chosen``): after hours of failed or paused wake-ups the lead had a backlog, and read it INBOX_ROWS a turn, woken again
# each TICK (2026-12-12: ten wake-ups in ten minutes for 189 receipts). A fresh burst is still given whole, over turns.
BACKLOG_SECONDS = 3600
BACKLOG_TOPICS = 12  # Topics the digest gives a line each, those with the newest receipts first; the others counted.
GOOD_ENDS = frozenset({"done", "waiting_user", "continued"})  # A turn that took its inbox and answered.
SETTLED = GOOD_ENDS & ENDED  # A turn whose receipts are never given back (``gives_back``) and never taken again.
# The inbox's archive (``archive_settled``): what every reader goes over stays this small however long a project runs.
ARCHIVE = "inbox-archive"  # projects/<id>/inbox-archive/<ms>-<hex>.jsonl, a receipt a line, never written again.
KEEP_LIVE = 200  # The newest receipts stay in the inbox (project_loop last_activity reads the newest one).
ARCHIVE_ABOVE = KEEP_LIVE + 100  # The inbox is tidied only past this many, so it is not done a few receipts at a time.
ARCHIVE_MOST = 100  # Receipts moved in one go: the project loop's look waits for it (2026-12-12: 300 took 6 s on the network disk).
HEAVY_TURNS = 12  # Non-revisit, non-retry turns in one topic before reuse requires an explicit reason.
HEAVY_LEAD_24H = 4  # Lead-dispatched turns to the same topic within 24 hours.
HEAVY_CTX_PCT = 60  # Latest context_tokens / context_window percentage.
HEAVY_CTX_FALLBACK = 500_000  # Fallback context_tokens threshold when the backend omits context_window.
HEAVY_STEERS = 2  # Mid-turn supplements already sent into the running job.
LEAD_WINDOW_SECONDS = 24 * 3600
ENDED_TOPICS_SHOWN = 8  # Older ended topics kept in full before folding; the rest are counted with tool hints.
MET_CHECKLIST_SHOWN = 5  # Most recently satisfied checklist items shown in a new session; older ones fold to ids.
STATE_PACK_BUDGET_BYTES = 36 * 1024  # Target byte ceiling for foldable state sections (inbox/questions/user words stay outside).
PROMPT_SAFE_BYTES = 140 * 1024  # Safe total prompt ceiling across Harnesses (headroom below agy CLI's ~191.6 KB cutoff).
MIN_STATE_BUDGET_BYTES = 4 * 1024  # Minimum floor for foldable state even when user input is huge.
TURN_TAIL_RESERVE_BYTES = 12 * 1024  # Reserve for separators and framing around rules, state pack, and user message.
LOGGER = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class PackBudget:
    """Budget constraints and logger for ``state_pack`` so foldable state never crowds out inbox or user words."""
    state_bytes: int | None = STATE_PACK_BUDGET_BYTES
    max_pack_bytes: int | None = None
    log: object = None

# What the lead may do itself, on any Harness: read and search, and its Bridge tools; it changes nothing and runs no command
# (the work is the threads'). Its turn is held to LEAD (core/harness.py): Claude Code gets Read, Grep and Glob, Codex its
# read-only sandbox with the Bridge's tools approved, Antigravity deny rules for file writes, commands and URL reads.
HELD_BY = (CONSULT, PROXY, READ)  # Stricter limits a turn may have already (app/turns/tool_limits.py): they stay.

# A project has no limit on its member topics at the same time, and its style no 派活 (deploys
# that would clash queue, the topics are not held back). An older record's or project-style.json's ``spawn`` is read past.
REPORT, DETAIL = "report", "detail"
STYLE_CHOICES = {REPORT: ("ask_only", "milestones", "each_thread", "verbose"), DETAIL: ("一行", "简", "全")}
STYLE_DEFAULT = {REPORT: "milestones", DETAIL: "简"}
REPORT_WORDS = {"ask_only": "只在需要用户定的时候说", "milestones": "只报里程碑和完成", "each_thread": "每个话题结束都报一句",
                "verbose": "详细，进展都报"}
# Which of a lead's report notes reach the owner under each ``report`` (app/project/project_loop.py report_out sends their words; the
# filter is here). What the owner is to decide is a question card of project_ask (WAVE12 C4), under every style: no note kind.
# ``ask`` was W0-2's note kind for it; app/project/project_tools.py project_note asks it with project_ask one release more.
ASK = "ask"
REPORT_KINDS = {"ask_only": (), "milestones": ("milestone", "finish"), "each_thread": ("milestone", "finish", "thread"),
                "verbose": ("milestone", "finish", "thread", "note")}


def style_of(record) -> dict:
    """The record's style with each missing or invalid choice at its default."""
    given = record.get("style") if isinstance(record.get("style"), dict) else {}
    return {name: given[name] if given.get(name) in choices else STYLE_DEFAULT[name]
            for name, choices in STYLE_CHOICES.items()}


STYLE_FILE = "project-style.json"  # <state>/: the style last set on any project, the next project's start.


def last_style(state_dir) -> dict:
    """The style ``keep_style`` saved last, each choice valid ({} when there is none): what a new project starts with."""
    saved = read_object(Path(state_dir) / STYLE_FILE)
    return {name: saved[name] for name, choices in STYLE_CHOICES.items() if saved.get(name) in choices}


def keep_style(state_dir, style) -> None:
    """Keep ``style`` (a record's, valid choices only) as the one a new project starts with."""
    write_json(Path(state_dir) / STYLE_FILE, {name: style[name] for name, choices in STYLE_CHOICES.items() if style.get(name) in choices},
               ensure_ascii=False, indent=1)


def reportable(style, kind) -> bool:
    """Whether a report note of ``kind`` (milestone, finish, thread, note) is for the owner under ``style`` (a record's style)."""
    return kind in REPORT_KINDS.get(style_of({"style": style})[REPORT], ())


def now_of(now=None) -> float:
    return time.time() if now is None else now


# The rules.

IDENTITY = (
    "[负责人规则]",
    "- 你是专项负责人：拆解、派发、跟进并验收跨话题推进的事，不自己改文件、跑命令或联网（这一轮只读，只能读文件、搜索和调用 Bridge 工具）。",
    "- 每轮开头的“专项状态”是磁盘上的真实状态（目标、话题清单、专项记忆、风格、收件箱和近 10 条决定），与记忆冲突时以它为准；作废记忆不再适用。",
    "- 一轮只做这一轮的判断，派完就结束，不等话题做完也不轮询：话题有了结果，会有下一轮叫醒你。",
)
# Without COVEY_PROJECT_AUTOWAKE=1 a topic's end wakes the lead no more (app/project/project_loop.py autowake_due): IDENTITY says so.
WOKEN = "话题有了结果，会有下一轮叫醒你。"
NOT_WOKEN = ("话题有了结果不会叫醒你（没开叫醒负责人）：它的回执留在收件箱，用户下次找你时一起读；"
             "别对用户说“我会跟进”“有结果我再告诉你”。")
assert any(WOKEN in rule for rule in IDENTITY)
# Who notes the owner's own words in a lead's topic: with 记忆自己长 reading them, the Bridge does as his in the project.
OWNER_REMEMBER = "用户说出这个专项里长期适用的做法、偏好或坑，"
LEAD_REMEMBER = ("你自己总结出的这个专项里长期适用的做法或坑（用户亲口说的由 Bridge 自动按原话记，你不用重复记），")
OWNER_FIXED = "用户纠正过的做法，用 project_remember 记下，之后照做。"
LEAD_FIXED = "用户纠正过的做法 Bridge 会照他的原话记下，你之后照做。"
CLOSE_ASK = ("专项状态里还在等答的问题卡，若用户已在别处定了或已过时，用 project_ask_close 收掉；收卡不算用户同意。")
RECEIPT_LINE = "一个话题只写一行：交给谁、做什么、结果回到哪里，如“→ T12：测一下 8 卡隔离下 SIGTERM 摘流，出结果直接发到这里”"
ANSWER_NOTE = ("[Bridge] 用户刚答了你的问题卡，这一轮回复会发给他：第一行直接写你据此定了什么、做了什么，不写客套开头；"
               f"只是派活或给话题加话，就{RECEIPT_LINE}。")
# A turn the owner is in (his words, turn_source behavior owner_words): how its reply reads, in the turn's message. Not in the
# rules: three of four of a lead's turns are wake-ups (the owner absent, the reply sent to no one), which read the same rules.
OWNER_NOTE = ("[Bridge] 用户在场，这一轮回复直发给他：第一行直接写结论或去向，不写客套开头；"
              f"只是派活或给话题加话，就{RECEIPT_LINE}，不复述任务说明。"
              "他问整体进展或复杂根因时，先一句话说顺不顺或给判断，再按话题分块用短列表写在做、停住、原因和补救，长明细收进 `<details>`。"
              "这一轮派出的话题结束会由 Bridge 直接把结论发给他，不要说“出结果后我发给你”。")
# The sources of a lead's turn whose reply the owner reads (core/turn_source.py): his own message (unstamped, LEGACY), what the
# butler relayed of his (RELAY) or handed over; not a wake-up's (WAKE) nor a consult's.
OWNER_PRESENT = (turn_source.LEGACY, turn_source.OWNER, turn_source.RELAY, turn_source.HANDOVER)
HANDOFF_ASK = "不抄本机路径；什么时候问用户话题自己知道，不用写“别问用户”。"
HANDOFF_RULE = ("任务说明写四样：" + HANDOFF_FOUR + "，再写清和哪条线衔接；几百字以内，用户原话 Bridge 会附上，不用抄。"
                + HANDOFF_ASK + HANDOFF_PLAIN + HANDOFF_EXAMPLE)
# Two layers: what the owner reads now, and the details he can open in the topic they came from. A report that reads as the
# topic's delivery pasted in is refused (app/project/project_tools.py report_fix), which also names the words to avoid.
REPORT_RULE = ("第一句写结论或要他定的事，单独一行；下面两三条短列表写关键变化和下一步或卡在哪，每条一句话，有交付物附可点链接。"
               "部署号、各档测试数和括号注释留在话题里，写一句“明细在 T12”。只报成果、实测发现、卡住的地方和要他定的事，"
               "不报派了哪些活和单测通过数。")
TOOL_RULES = (
    "- 下文工具都是 Bridge MCP 工具（mcp__bridge__<工具名> 或 mcp_bridge_<工具名>）。派活：一件有交付的事开一个话题"
    "（project_topic_start），可以并行开，同一仓库的下一批、文档同步、独立验收也算另一件事；只有同一件事的返工、纠偏，"
    "或接着改它还没合入的改动，才用 project_topic_send 发回原话题，不往正在跑的话题里塞新活；要旧话题的背景做另一件事用 "
    "project_topic_fork。派之前先看专项状态和 topics_search，别和在做的撞车。",
    "- " + HANDOFF_RULE + "别的话题刚定的决定写进去；相关的全局资料（话题看不到）把短码填进 memory，由 Bridge 按原文带上。",
    "- 评估或比较几种做法默认只开一个话题；只有用户明确要求换不同模型独立对比且有依据时，才开两个不同模型的只出方案话题，两边结束后汇总取舍依据与未决问题。",
    "- 有意义的判断或进展用 project_note 记在专项卡上，定下的决定标 decision；要告诉用户的才标 report（不每步都报）。"
    "标 report 的正文直接给用户看：" + REPORT_RULE,
    "- 要用户定的事用 project_ask（每题写 kind，一次最多 4 题，未答旧题自动合并，任何汇报风格都出卡），不在回复里顺口问。" + CLOSE_ASK,
    "- 用户亲自发言或答问题卡的这一轮提出本专项外的新需求（另开新专项、转给别的专项、开专项外独立话题、建或改、停周期任务）时，"
    "用 project_ask_butler 转交管家，回复里说一句已转给管家，不要让用户再去私聊重说；本专项内的拆分和派活照旧自己做，"
    "叫醒轮和管家转来的轮不能转交。",
    "- 专项目标与完成标准用 project_goal 写成一两句白话给用户看，只写目标不写进度，目标变了再更新。",
    "- " + OWNER_REMEMBER + "用 project_remember 记下（rule 规矩 / note 资料，当场生效，标“负责人记的”）；"
    "用户答过的题 Bridge 已自动记，不用重复记。调整汇报频率用 project_style。",
    "- 专项记忆出错、过时或重复时用 project_memory_revise 改或收起，不再追加“作废”条；用户定的规矩不能自行改。"
    "发版号、线上版本、余量和进度等瞬时现状写 project_note，不写进记忆。",
    "- 目标达成且话题都结束后才 project_finish；收尾前抽查关键产物与检查点自检（只提 PR 或合了没部署不算做完）。"
    "整理专项收进来的专项，用户在场说话或你派过活前不能收尾。停专项内的话题用 project_topic_stop。",
    f"- 部署和其他要用户点头的事（{ASK_SHORT}）你不替用户决定。部署先看记忆：用户亲口说过改完就部署的，派活时把那条短码填进 memory，"
    "话题检查通过后自己部署，你不再合并问；没说过的，合进主干的话题（仓库合入就自动上线的停在合入前）列在“合进待部署”，攒到合适时机用 project_ask"
    "（kind=deploy，填 deploy 并标 grants_approval）一次问，用户同意后拿到的授权凭证（72 小时内单次有效）派发时填 approval，"
    "话题只认 Bridge 写在交接说明开头的同意句。"
    "其余几类由话题照规矩问用户。话题里问到用户的选择题，不由你答（分流还没开）。",
    "- 叫醒你的轮回复不发给用户，只写几行调度记录（调了什么、在等什么），不写给人看的汇报：要定用 project_ask，"
    "要报用 project_note 标 report，派活本身不另报。收件箱标“结论已由 Bridge 直接发给用户”的回执不再标 report 转述，"
    "只有新增判断或下一步要他定时才报一句。",
)
NOT_YET = "话题里问到用户的选择题，不由你答（分流还没开）。"  # The tail of a TOOL_RULES line while COVEY_PROJECT_TRIAGE is off.


def _line(rules, head) -> str:
    """The one line of ``rules`` that starts with ``head``."""
    [found] = [rule for rule in rules if rule.startswith(head)]
    return found


TOPIC_FIRST_LINES = {
    IDENTITY[1]: (
        "- 你是专项负责人，把几条互相依赖的线合到一起：你负责拆分并行短话题、衔接依赖、裁决冲突、综合各线结论后再汇报，"
        "以及整体验收（多个话题各改了分支要合流时，另开一个干净话题专门合并与验证），不自己改文件、跑命令或联网（只读），"
        "也不转述原话或替 Bridge 记进度。",),
    TOOL_RULES[0]: (
        TOOL_RULES[0],
        "- 开工第一轮先拆分任务：定清拆成哪几条线、各自交付和依赖关系，用 project_note 标 decision 记一句；"
        "开工前能想清、错了代价高的事按下面问用户的那条先问清再派。",
        "- 只在跨线影响、方案冲突或整体验收时介入；单条线内部的细节、文案和回看不插手，用户微调某条线时请他直接去该话题说。",
        "- 只需一个话题就能做完的事不建专项：还没话题时先 project_topic_start 派出，再用 project_downgrade 降为普通话题并写 why；"
        "已有 1 个话题直接降，回复一句话说明哪个话题接着做。叫醒轮不降（改用 project_note 标 report 建议点「不要专项」）；已有两个以上话题不能降。",),
    _line(TOOL_RULES, "- 要用户定的事用 project_ask"): (
        f"- 什么时候问用户按代价分三档：{ASK_SHORT}照常问（部署按下面那条）；"
        "错了代价高且开工前能想清的（资源规模、实验设计、耗时一天以上的路线、找谁、对外呈现）派活前一次问清；"
        "错了代价低、能撤回的（拆分细节、命名、默认值、方案微调、文案、调研范围）按推荐直接做，不发 kind=\"other\" 的问题卡，"
        "影响外部行为或默认值的顺带写一句选了哪个、怎么改回。"
        "要问的用 project_ask（每题写 kind，一次最多 4 题，未答旧题自动合并）；要不要停整个专项也用它问。" + CLOSE_ASK,),
}
FINISH_LINE = _line(TOOL_RULES, "- 目标达成且话题都结束后才 project_finish")
TOPIC_FIRST_LINES[FINISH_LINE] = (
    FINISH_LINE + "若没有专门评审的线，收尾前用 project_topic_start 开一个只读验收话题对照完成标准逐条核对（有依据可换模型，至少是新话题），确认无缺再收尾。",)


def topic_first_lines(rules) -> tuple:
    """``rules`` (IDENTITY, TOOL_RULES) as 话题优先 has them: each line TOPIC_FIRST_LINES rewrites in its place, the others as
    they are."""
    return tuple(new for rule in rules for new in TOPIC_FIRST_LINES.get(rule, (rule,)))
TRIAGE_RULES = (
    "- 分流：话题选择题会先交给你（专项状态“交给你的话题问题”），1 分钟内不处理则转给用户。"
    "只依据有效的用户规矩、有出处的同范围决定或用户原话，用 project_answer 代答，evidence 写专项记忆短码或 msg:<消息 id>"
    "（标“负责人记的”不能单独作依据），答案写选项原文；被拒就转给用户。用户不同意会在话题里说。",
    f"- 拿不准、缺依据、涉及{ASK_SHORT}或撤不回的操作，用 project_escalate 转给用户并写清 why；自由文字题不交给你。" + OWNER_FIXED,
)
COLLAB_RULES = (
    f"- 目标检查表：第一轮用 project_checklist 拆分完成标准，每条带不超 {project_checklist.SHORT} 字短标题（title）、交付话题、依赖、证据和缺口；"
    "标题、标准和动作名都用平常话写，不拼硬译简称（会反复带进后续每轮），目标变了再改。",
    "- 收到 thread_end 或 collab_gap 时核对检查表：抽查产物、检查跨线冲突与前置依赖；原话题交付有缺口才返工，上一轮已交付要推进下一件事则新开话题补齐，协作缺口处理完用 close_gaps 说明。",
    "- 核对过证据再标 done（写提交号、产物路径或自检）；未满足或有未关缺口时 project_finish 会拒绝。"
    "用户说不要了才标 dropped（evidence 写 msg:<id> 或 ask:<token>）；需定范围或取舍用 project_ask。",
    "- 下一步要用户亲自做时写 waiting_on=owner，gap 用动词写清要做什么并同一轮 project_ask 问他；要他去某话题说就把该话题挂到 topic/topics。",
    "- collab_answered 仅供你参考；向用户汇报只说新增判断（说条目内容不说编号），不复述话题或汇总方结论。",
    "- 简报：第一轮用 project_goal 的 background 写背景，用 project_checklist 的 actions 拆 3–8 个动作（带条目、话题和 note），派活时挂 action/item。",
)
PRACTICE = "\n".join((
    "[派活与提问]",
    "- 派活前先核对点名的文件、目录和前提，读不到的写明让话题先查，避免多个话题重复问同一小错。",
    "- project_ask 每题只问一件事，题面和选项用平常话写（答案会记成长期决定），缺背景补 context；"
    "单选题推荐项排第一、标“（推荐）”，description 一句话写不选的代价。",
))


def style_rule(style) -> str:
    return f"- 汇报风格：{REPORT_WORDS[style[REPORT]]}；说明的详细程度“{style[DETAIL]}”。"


def lead_rules(style=None, practice=PRACTICE, *, noted: bool = False, state_dir=None) -> str:
    """The lead's rules: identity (NOT_WOKEN for WOKEN without COVEY_PROJECT_AUTOWAKE=1), tools, the style as the record has it,
    the practice layer (``practice``, PRACTICE by default), then what the owner added to them in ``state_dir``
    (core/role_rules.py, none without a state directory). The language rule is the bridge rules' (app/prompts.py
    LANGUAGE_RULE), said there once. With 协作 on
    (COVEY_COLLAB=1) the lead's duty to the goal (``COLLAB_RULES``) follows the tools; with the triage its rules
    (``TRIAGE_RULES``, the grounds an answer names among them). ``noted``: the Bridge notes the owner's own words of the lead's topic
    (记忆自己长): project_remember is for the lead's own summaries (``LEAD_REMEMBER``). With 话题优先 on (COVEY_TOPIC_FIRST=1)
    identity and tools are its version (``topic_first_lines``); off, they are as they were."""
    first = topic_first.enabled()
    rules = topic_first_lines(TOOL_RULES) if first else TOOL_RULES
    tools = rules if not triage.enabled() else (*(rule.replace(NOT_YET, "") for rule in rules), *TRIAGE_RULES)
    if noted:
        tools = tuple(rule.replace(OWNER_REMEMBER, LEAD_REMEMBER).replace(OWNER_FIXED, LEAD_FIXED) for rule in tools)
    if turn_source.enabled():
        tools = (*tools, *COLLAB_RULES)
    identity = topic_first_lines(IDENTITY) if first else IDENTITY
    identity = identity if projects.autowake_enabled() else tuple(rule.replace(WOKEN, NOT_WOKEN) for rule in identity)
    layers = [*identity, *tools, style_rule(style_of({"style": style})) if style else style_rule(STYLE_DEFAULT)]
    from covey.core import web_sync
    if web_sync.primary_configured():
        from covey.app import prompts
        layers.append(prompts.PEER_READ_RULE)
    if practice:
        layers.append(practice)
    return role_rules.with_addition("\n".join(layers), state_dir, "lead")


# The record's lists.

def entry(text, *, limit=TEXT, lines=False, **fields) -> dict:
    """A row of the record's lists: ``text`` on one line, cut to ``limit`` (None: whole, a note and a finish summary
    app/project/project_tools.py text_of held to NOTE_TEXT 字 already); ``lines``: with its lines kept (core/text.py kept_lines: a
    note and a finish summary, which the owner reads as Markdown, app/project/project_loop.py report_body)."""
    text = kept_lines(text) if lines else " ".join(str(text or "").split())
    return {"id": secrets.token_hex(3), "at": time.time(), "text": text[:limit], **fields}


def append(state_dir, project_id, field, item, kept) -> dict:
    """``item`` at the end of the record's list ``field`` (the oldest dropped past ``kept``); the record."""
    def change(record):
        rows = record.get(field)
        rows = record[field] = rows if isinstance(rows, list) else []
        rows.append(item)
        del rows[:-kept]
    return projects.update(state_dir, project_id, change)


def library_index(state_dir, project_id) -> list:
    """The project's library (the files the owner gave it and what its topics delivered) as index lines, at most 2 KB
    (core/project_library.py): none without COVEY_PROJECT_MEMORY=1."""
    if not projects.memory_enabled():
        return []
    labels = {topic: topic_label(state_dir, topic) or topic[:8] for topic in {row["topic_id"] for row in project_library.entries(state_dir, project_id)} if topic}
    return project_library.index_lines(state_dir, project_id, labels=labels)


# The inbox.

def inbox_dir(state_dir, project_id) -> Path:
    return projects.folder(state_dir) / project_id / "inbox"


_RECEIPT_TAIL_RE = re.compile(r"（(?:全文|原话全文见)\s+[^）]+）$")


def clip_receipt(text, limit=RECEIPT_CHARS) -> str:
    """Trim redundant intra-line whitespace while preserving line breaks, clipping to ``limit`` characters with an
    ellipsis and keeping a trailing full-text file reference intact when present."""
    lines = [" ".join(line.split()) for line in str(text or "").splitlines()]
    body = "\n".join(line for line in lines if line)
    if len(body) <= limit:
        return body
    match = _RECEIPT_TAIL_RE.search(body)
    if match and len(match.group(0)) < limit - 20:
        tail = match.group(0)
        head = body[:match.start()].rstrip()
        room = max(1, limit - len(tail))
        clipped = head if len(head) <= room else head[:room - 1].rstrip() + "…"
        return clipped + tail
    return body[:max(1, limit - 1)].rstrip() + "…"


def receipt_order(item) -> tuple[float, str]:
    """Chronological sort key for inbox receipts so deterministic ids sort at their timestamp alongside timestamp ids."""
    at = item.get("at")
    when = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0
    return when, str(item.get("id") or "")


def add_receipt(state_dir, project_id, kind, text, thread="", at=None, relayed=False, message_id="",
                receipt_id="", job="") -> dict:
    """One receipt in the inbox (what a member's turn did, a question held, what the owner said in a member topic): a file of
    its own, named in the order they came (or by a caller-supplied deterministic ``receipt_id``, idempotent under lock so
    crash-retried writers never duplicate or clobber ``taken_by``, the archive's copy counted: ``archive_settled``). ``label``:
    its topic's number (T12) as it is when written, kept when it has one (W2-C: the pack names the topic so, not by its id).
    ``relayed``: the member turn's result went to the owner already (app/project/project_loop.py after_runner), kept only when
    true. ``message_id``: the owner's message a ``start`` came of (app/project/projects.py step_receipt;
    app/project/project_loop.py started_by), kept only when given."""
    stamp = now_of(at)
    thread = str(thread or "")
    label = topic_label(Path(state_dir), thread) if thread else ""
    rid = str(receipt_id or "").strip()
    item = {"id": rid or f"{int(stamp * 1000):013d}-{secrets.token_hex(2)}", "kind": cut(kind, 20), "thread": thread,
            **({"label": label} if label else {}),
            "text": clip_receipt(text, RECEIPT_CHARS), "at": stamp, "taken_by": "",
            **({"relayed": True} if relayed else {}), **({"message_id": str(message_id)} if message_id else {}),
            **({"job": str(job)} if job else {})}
    path = inbox_dir(state_dir, project_id) / (item["id"] + ".json")
    if rid:
        with resource_lock("record", path):
            existing = read_for_write(path) or dict(archived(state_dir, project_id).get(rid))
            if existing.get("id"):
                return existing
            write_json(path, item, ensure_ascii=False, indent=1)
        return item
    write_json(path, item, ensure_ascii=False, indent=1)
    return item


RECEIPT_DONE = "done"  # {why, at}: a receipt the Bridge settled for the lead (app/project/triage.py: its question went to the owner).


def settle_receipt(state_dir, project_id, receipt_id, why) -> bool:
    """Mark the inbox's receipt ``receipt_id`` settled (``RECEIPT_DONE``, with ``why``), under its lock: no wake-up turn is
    queued for it and no lead turn takes it any more (``take_receipts``; app/project/project_loop.py inbox), but one that has it
    already reads it again on a second call. Whether it was marked now (False: none such, settled before, or archived: a
    lead turn that ended well read it, ``archive_settled``); one that cannot be read raises core/state.py Unreadable and is
    left as it is. W2-C."""
    path = inbox_dir(state_dir, project_id) / f"{receipt_id}.json"
    if not receipt_id or not path.exists():
        return False
    with resource_lock("record", path):
        item = read_for_write(path)  # Unreadable (an OSError) leaves it as it is.
        if not item.get("id") or item.get(RECEIPT_DONE):
            return False
        item[RECEIPT_DONE] = {"why": str(why or "")[:40], "at": time.time()}
        write_json(path, item, ensure_ascii=False, indent=1)
    return True


def gives_back(job) -> bool:
    """Whether the receipts the lead's turn ``job`` (its record; {} when it is gone) took are the lead's to read again: it did
    not end well and is not running, and the owner did not stop it (core/jobs.py owner_stopped, W2-C: his stop is not
    undone by a wake-up for the same receipts; the next turn's pack says how many it left, ``stopped_block``)."""
    status = job.get("status")
    return status not in GOOD_ENDS and status not in RUNNING and not owner_stopped(job)


def took_it(state_dir, taken_by, key) -> bool:
    """Whether the receipts job ``taken_by`` took are still the lead's to read for job ``key``: its own, or those of a turn
    that did not end well and the owner did not stop (``gives_back``: the receipts it was given may never have been read)."""
    if not taken_by or taken_by == key:
        return True
    return gives_back(read_job_record(job_file(state_dir, taken_by)) or {})


def settled_for_good(item, job) -> bool:
    """Whether the receipt ``item`` changes no more and no turn reads it again (``job``: the record of the lead turn that took
    it, {} for none): a turn took it that ended well or that the owner stopped, which never gives it back (``gives_back``) and
    lets no other turn take it (``took_it``); or the Bridge settled it (``settle_receipt``) and no turn has it, or the one
    that has it ended (``_waiting`` gives a settled one only to the turn that had it, on its second call)."""
    status = job.get("status")
    if not item.get("taken_by"):
        return bool(item.get(RECEIPT_DONE))
    return status in SETTLED or status in ENDED and (owner_stopped(job) or bool(item.get(RECEIPT_DONE)))


class Taken(list):
    """The receipts a turn is given whole (``take_receipts``, ``peek_receipts``), oldest first; ``folded``: the older ones it
    takes with them as one digest (``chosen``, ``inbox_block``), oldest first; ``left``: how many more are the lead's to read,
    given to a later turn (the pack says so, ``inbox_block``)."""
    left = 0
    folded = ()


def chosen(items, limit, now=None) -> Taken:
    """Of ``items`` (the receipts the lead has to read, oldest first) the ``limit`` a turn is given whole: those to look at
    first (FIRST_KINDS), then the newest of the rest (W2-C: an inbox that grew past ``limit`` gave the oldest, which a
    wake-up of long ago was about); oldest first. Of the others, those that came BACKLOG_SECONDS or more before ``now``
    (none without it) and that the lead need not act on one by one (not WHOLE_KINDS) are ``folded``; ``left`` the rest."""
    first = [item for item in items if item.get("kind") in FIRST_KINDS]
    rest = [item for item in items if item.get("kind") not in FIRST_KINDS]
    picked = {id(item) for item in (first[::-1] + rest[::-1])[:max(0, limit)]}
    found = Taken(item for item in items if id(item) in picked)
    over = [item for item in items if id(item) not in picked]
    if now is not None:
        found.folded = [item for item in over if item.get("kind") not in WHOLE_KINDS
                        and now - receipt_order(item)[0] >= BACKLOG_SECONDS]
    found.left = len(over) - len(found.folded)
    return found


def _inbox_records(state_dir, project_id) -> list[tuple[Path, dict]]:
    """``(path, cached_record)`` for every receipt JSON in the project's inbox, backed by stat-validated caches."""
    folder = inbox_dir(state_dir, project_id)
    out = []
    for name, _, _, _ in file_cache.dir_entries(folder, ".json", dots=False):
        path = folder / name
        item = file_cache.read_object_cached(path, copy_result=False)
        if item:
            out.append((path, item))
    return out


def _waiting(state_dir, project_id, key) -> list:
    """(path, receipt) of each receipt the lead's turn ``key`` has to read (``took_it``), oldest first; read only. None is in
    the archive: ``archive_settled`` moves only those no turn reads again."""
    takers = {}  # A turn's record is read once.
    found = []
    for path, item in _inbox_records(state_dir, project_id):
        taker = item.get("taken_by")
        if taker not in takers:
            takers[taker] = took_it(state_dir, taker, key)
        if item.get(RECEIPT_DONE) and (not key or taker != key):
            continue  # Settled by the Bridge (``settle_receipt``): no turn's to read, nor counted as left.
        if item.get("id") and takers[taker]:
            found.append((path, dict(item)))
    found.sort(key=lambda pair: receipt_order(pair[1]))
    return found


def take_receipts(state_dir, project_id, key, limit=INBOX_ROWS, now=None) -> Taken:
    """The receipts the lead's turn ``key`` has not read, at most ``limit`` whole (``chosen``: what to look at first, then the
    newest) and the backlog folded, oldest first, all marked as taken by it (a second call of the same turn gives them
    again); ``left``, how many it was not given. ``now``: what the backlog's age is told from (time.time() when not given)."""
    waiting = _waiting(state_dir, project_id, key)
    paths = {id(item): path for path, item in waiting}
    picked = chosen([item for _, item in waiting], limit, now_of(now))
    found, folded = Taken(), []
    for item, into in [*((item, found) for item in picked), *((item, folded) for item in picked.folded)]:
        path = paths[id(item)]
        with resource_lock("record", path):
            item = read_object(path)
            if not item.get("id") or not took_it(state_dir, item.get("taken_by"), key):
                continue  # Another turn took it meanwhile.
            if item.get(RECEIPT_DONE) and item.get("taken_by") != key:
                continue  # Settled by the Bridge before this turn had it (``settle_receipt``).
            if item.get("taken_by") != key:
                item["taken_by"] = key
                write_json(path, item, ensure_ascii=False, indent=1)
        into.append(item)
    found.left, found.folded = picked.left, folded
    return found


def taken_by_turn(state_dir, project_id, keys) -> dict:
    """{key: the receipts the lead's turn ``key`` took (``take_receipts``), oldest first} for each of ``keys``: the inbox gone
    over once, its archive asked for the rest (``archived``: the inbox's copy of one counts; an archive that does not read
    is logged and left out). Copies; reads only."""
    found = {str(key): [] for key in keys if key}
    live = set()
    for _, item in _inbox_records(state_dir, project_id):
        live.add(item.get("id"))
        if item.get("taken_by") in found:
            found[item["taken_by"]].append(dict(item))
    try:
        store = archived(state_dir, project_id) if found else None
    except OSError as exc:
        LOGGER.warning("inbox archive of %s does not read (%s): the inbox's receipts only", project_id, type(exc).__name__)
        store = None
    for key, rows in found.items():
        rows += [dict(item) for item in (store.taken(key) if store else ()) if item["id"] not in live]
        rows.sort(key=receipt_order)
    return found


def taken_receipts(state_dir, project_id, key) -> list:
    """The receipts the lead's turn ``key`` took (``take_receipts``), oldest first, from the inbox and its archive; reads only."""
    return taken_by_turn(state_dir, project_id, (key,)).get(str(key), []) if key else []


def inbox_items(state_dir, project_id) -> list:
    """Every receipt of the project's inbox, read or not, oldest first: the 协作 gaps are read from them
    (core/project_checklist.py gaps; a gap is never archived, NEVER_ARCHIVED), and a question's receipts the Bridge settles
    (app/project/triage.py settle_receipt: untaken ones, which are never archived either). Reads only."""
    rows = [dict(item) for _, item in _inbox_records(state_dir, project_id) if item.get("id")]
    rows.sort(key=receipt_order)
    return rows


# The inbox's archive: a long project's inbox gathered every receipt (2026-12-12: 2,258 in nine days, every reader going
# over them; the web page's build of the lead's, once per lead turn with a report, for seconds). Those that change no more
# leave for segments (a receipt a line, each segment written whole once and never again); the newest KEEP_LIVE stay, and so
# do the kinds read from the inbox's files by others: a 协作 gap until the lead closes it (core/project_checklist.py gaps),
# the project's ``start`` (app/project/projects.py has_receipt) and a member's ask (app/butler/butler_asks.py
# taken_member_asks, _lead_inbox_job: the 交回 of the answer and the ask's state).
NEVER_ARCHIVED = (collab.RECEIPT_GAP, "start", "member_ask")
ARCHIVES_KEPT = 32  # Projects whose archive is kept read (``archived``), the one asked for longest ago let go first.


def archive_dir(state_dir, project_id) -> Path:
    return projects.folder(state_dir) / project_id / ARCHIVE


def _segment(path) -> dict:
    """{id: receipt} of the archive's segment at ``path``; a line that does not read is logged and left out (a segment is
    written whole by a rename, ``archive_settled``, so none should). An OSError of the disk's is the caller's."""
    found = {}
    text = file_cache.retry_transient(lambda: path.read_text(encoding="utf-8"))
    for number, line in enumerate(text.splitlines(), 1):
        try:
            item = json.loads(line)
        except ValueError:
            LOGGER.warning("inbox archive %s: line %d does not read; left out", Path(path).name, number)
            continue
        if isinstance(item, dict) and item.get("id"):
            found[str(item["id"])] = item
    return found


@dataclasses.dataclass(frozen=True)
class Archived:
    """What a project's archive holds, as its segments (``names``, with their inodes) say: the last copy of each receipt
    (``items``: a later segment's over an earlier one's, a receipt changed while it was moved having been moved again) and
    the ids of those each lead turn took (``takers``). The receipts are kept, not read again: the web page asks for every
    reported turn's at each build, and a segment is never written again (about 2 KB a receipt in memory; ARCHIVES_KEPT)."""
    folder: Path
    names: tuple
    items: Mapping[str, dict]
    takers: Mapping[str, tuple]

    def get(self, rid) -> dict:
        """The archive's copy of receipt ``rid`` ({} for none); the index's own: change nothing in it."""
        return self.items.get(str(rid), {})

    def taken(self, key) -> list:
        """The archived receipts the lead's turn ``key`` took, in no order; the index's own: change nothing in them."""
        return [self.items[rid] for rid in self.takers.get(str(key), ())]


_archives: OrderedDict[str, Archived] = OrderedDict()  # archive folder -> its index as last read
_archives_lock = threading.Lock()


def archived(state_dir, project_id) -> Archived:
    """The index of the project's archive (``Archived``), read again only from a segment it has not seen. The listing is the
    disk's, not the 本机实时通道's copy: a receipt moved a moment ago is seen at once by a writer that would write it again
    by its id (``add_receipt``). One that cannot be listed or read raises the OSError (an archive taken for empty would let
    that writer write a receipt again)."""
    folder = archive_dir(state_dir, project_id)
    try:
        with os.scandir(folder) as found:
            names = tuple(sorted((entry.name, entry.inode()) for entry in found
                                 if entry.name.endswith(".jsonl") and not entry.name.startswith(".")))
    except FileNotFoundError:
        names = ()
    with _archives_lock:
        kept = _archives.get(str(folder))
        if kept is not None:
            _archives.move_to_end(str(folder))
    if kept is not None and kept.names == names:
        return kept
    grown = kept is not None and names[:len(kept.names)] == kept.names
    items = dict(kept.items) if grown else {}
    for name in names[len(kept.names) if grown else 0:]:
        items.update(_segment(folder / name[0]))
    takers = {}
    for rid, item in items.items():
        if item.get("taken_by"):
            takers.setdefault(str(item["taken_by"]), []).append(rid)
    index = Archived(folder, names, MappingProxyType(items), MappingProxyType({key: tuple(ids) for key, ids in takers.items()}))
    with _archives_lock:
        _archives[str(folder)] = index
        _archives.move_to_end(str(folder))
        while len(_archives) > ARCHIVES_KEPT:
            _archives.popitem(last=False)
    return index


def archive_settled(state_dir, project_id, most=ARCHIVE_MOST) -> tuple[int, int]:
    """Move up to ``most`` of the oldest receipts that change no more (``settled_for_good``) out of the project's inbox, once it
    holds more than ARCHIVE_ABOVE: written to a new segment of its archive first (one archived as it is now already is not
    written again), then each one's file removed under its lock if it is still what was archived. One changed meanwhile
    stays (the inbox's copy counts, a later call moves it again); one whose removal failed stays too, in both, the inbox's
    counting. The newest KEEP_LIVE stay, and NEVER_ARCHIVED kinds. (receipts moved, receipts left in the inbox); an OSError
    of the disk's is the caller's."""
    listed = len(file_cache.dir_entries(inbox_dir(state_dir, project_id), ".json"))
    if listed <= ARCHIVE_ABOVE:
        return 0, listed
    records = sorted(_inbox_records(state_dir, project_id), key=lambda pair: receipt_order(pair[1]))
    jobs = {}
    candidates = []
    for path, item in records[:-KEEP_LIVE]:
        taker = str(item.get("taken_by") or "")
        if taker and taker not in jobs:
            jobs[taker] = read_job_record(job_file(state_dir, taker)) or {}
        if item.get("id") and item.get("kind") not in NEVER_ARCHIVED and settled_for_good(item, jobs.get(taker, {})):
            candidates.append((path, item))
        if len(candidates) >= most:
            break
    if not candidates:
        return 0, len(records)
    store = archived(state_dir, project_id)
    fresh = [item for _, item in candidates if store.get(item["id"]) != item]
    if fresh:
        segment = archive_dir(state_dir, project_id) / f"{int(time.time() * 1000):013d}-{secrets.token_hex(2)}.jsonl"
        write_private_text(segment, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in fresh))
    moved = 0
    for path, item in candidates:
        try:
            with resource_lock("record", path):
                if read_for_write(path) != item:
                    continue  # Changed since it was read and archived: the inbox's copy counts until a later call.
                path.unlink(missing_ok=True)
        except OSError as exc:
            LOGGER.warning("inbox archive: %s stays in the inbox (%s); a later call removes it", path.name, type(exc).__name__)
            continue
        file_cache.drop(path)
        moved += 1
    if moved:
        file_cache.drop(inbox_dir(state_dir, project_id))  # The 本机实时通道's copy lists it again now, not at its next look.
    return moved, len(records) - moved


# The pack.

def _is_lead_turn(record) -> bool:
    """Whether job record ``record`` was handed to the topic by a project lead."""
    source = record.get("turn_source")
    if isinstance(source, dict):
        return source.get("kind") == turn_source.LEAD or source.get("via") == "lead"
    return str(record.get("message_id") or "").startswith("main-")


def _active_steers(state_dir, running_job) -> int:
    """Count non-merged supplements sent into the currently running job."""
    if not running_job:
        return 0
    key = str(running_job.get("key") or job_key(running_job.get("message_id"), running_job.get("job_id")))
    if not key:
        return 0
    started = board_read.started_at(running_job) or 0.0
    since = max(0.0, started - deliveries.CLOCK_SLACK) if started else 0.0
    count = 0
    for path in deliveries.written_since(state_dir, since):
        item = deliveries.read_delivery(path)
        if (isinstance(item, dict) and item.get("job_key") == key
                and item.get("status") in {"sent", "read", "held"} and not item.get("merged")):
            count += 1
    return count


def _write_branches(state_dir, topic_id) -> str:
    """Short label of write-mode repository branches recorded on ``topic_id``, or ''."""
    data = read_object(topic_file(Path(state_dir), topic_id))
    repos = data.get("repos") if isinstance(data.get("repos"), list) else []
    branches = []
    for repo in repos:
        if isinstance(repo, dict) and repo.get("mode") == "write":
            branch = str(repo.get("branch") or "").strip()
            if branch and branch not in branches:
                branches.append(branch)
    if not branches:
        return ""
    return branches[0] if len(branches) == 1 else f"{branches[0]} 等 {len(branches)} 个"


def topic_load(state_dir, topic_id, records=None, *, now=None, queued_override=None) -> dict:
    """Shared load summary for a member topic (used by both ``member_row`` and ``project_topic_send``'s guard)."""
    now = time.time() if now is None else float(now)
    if records is None:
        records = sorted(topic_job_records(state_dir, topic_id), key=lambda r: int(r.get("job_id") or 0))
    counted = [r for r in records
               if not str(r.get("message_id") or "").startswith(revisits.PREFIX) and not r.get("retry_of")]
    turns = len(counted)
    cutoff = now - LEAD_WINDOW_SECONDS
    lead_24h = sum(1 for r in counted if _is_lead_turn(r) and (epoch_seconds(r.get("created_at")) or 0.0) >= cutoff)
    ctx_tokens, ctx_window, ctx_pct = 0, 0, None
    for r in reversed(records):
        tokens = r.get("context_tokens")
        if type(tokens) is int and tokens > 0:
            ctx_tokens = tokens
            window = r.get("context_window")
            if type(window) is int and window >= tokens:
                ctx_window = window
                ctx_pct = round(tokens * 100 / window)
            break
    live_jobs = [r for r in records if r.get("status") in RUNNING]
    running_job = next((r for r in live_jobs if r.get("status") in {"running", "cancel_requested"}), None)
    queued = max(0, len(live_jobs) - 1)
    if queued_override is not None:
        queued = max(queued, int(queued_override))
    running_minutes = 0
    if running_job is not None:
        started = board_read.started_at(running_job) or 0.0
        if started and now > started:
            running_minutes = int((now - started) // 60)
    steers = _active_steers(state_dir, running_job)
    latest = newest_turn(records) or {}
    latest_status = str(latest.get("status") or "")
    auto_retry = (latest_status in ENDED or latest_status == "continued") and retry_pending(latest)
    reasons = []
    if lead_24h >= HEAVY_LEAD_24H:
        reasons.append(f"近 24 小时已派 {lead_24h} 轮")
    if turns >= HEAVY_TURNS:
        reasons.append(f"累计 {turns} 轮")
    if ctx_pct is not None and ctx_pct >= HEAVY_CTX_PCT:
        reasons.append(f"上下文已占 {ctx_pct}%")
    elif ctx_pct is None and ctx_tokens >= HEAVY_CTX_FALLBACK:
        reasons.append(f"上下文约 {ctx_tokens // 1000}k")
    if queued > 0:
        reasons.append(f"已有 {queued} 轮在排队")
    if steers >= HEAVY_STEERS:
        reasons.append(f"本轮已补充 {steers} 次")
    return {
        "turns": turns,
        "lead_24h": lead_24h,
        "ctx_tokens": ctx_tokens,
        "ctx_window": ctx_window,
        "ctx_pct": ctx_pct,
        "queued": queued,
        "running_minutes": running_minutes,
        "steers": steers,
        "branch": _write_branches(state_dir, topic_id),
        "auto_retry": auto_retry,
        "reasons": reasons,
        "heavy": bool(reasons),
    }


def member_row(state_dir, topic_id) -> dict:
    """One member topic as the pack's table has it: label, title, status words, load summary, one sentence (an ended turn's: its checkpoint's
    phase and delivery, else its reply's opening, core/checkpoint.py turn_summary), deliverables, whether a turn runs. With
    话题优先 on, a failed turn whose automatic retry is to come says so (the lead was not woken for it)."""
    records = sorted(topic_job_records(state_dir, topic_id), key=lambda r: int(r.get("job_id") or 0))
    running_job = next((r for r in records if r.get("status") in {"running", "cancel_requested"}), None)
    # A member quiet a month has its turns in jobs/archive/ only (core/jobs.py topic_turns): its latest says how it ended.
    latest = running_job or newest_turn(records) or newest_turn([*islice(topic_turns(state_dir, topic_id), 3)]) or {}
    status = str(latest.get("status") or "")
    path = str(latest.get("checkpoint_path") or "")
    checkpoint = read_checkpoint(Path(path)) if path else {}
    from covey.core import waiting
    from covey.core.store import directory_store
    topic_qs = ([row for _, row in directory_store(Path(state_dir) / "questions").query(topic_id=topic_id)]
                if status in RUNNING or status == "waiting_user" else ())
    wait = waiting.waiting_on((latest,), topic_qs) if latest and (topic_qs or status == "waiting_user") else None
    is_live = status in RUNNING or status == "waiting_user"
    is_waiting = status == "waiting_user"
    if status in RUNNING and wait is not None and wait.actionable_owner:
        status_words, said = "等用户回答", last_line(latest.get("status_message"))
        is_live, is_waiting = True, True
    elif status in RUNNING:
        phase = str(latest.get("phase") or "")
        status_words = "在做"
        said = phase if phase and phase not in UNSET_PHASES else str(latest.get("user_text") or "").split("\n", 1)[0]
    elif status == "waiting_user":
        if wait is not None and wait.only_set_aside:
            status_words, said = "已结束", turn_summary(latest, checkpoint, LINE)
            is_live, is_waiting = False, False
        elif wait is not None and wait.party == waiting.LEAD:
            status_words, said = "等负责人分流", last_line(latest.get("status_message"))
            is_live, is_waiting = True, False
        else:
            status_words, said = "等用户回答", last_line(latest.get("status_message"))
    elif status in ENDED or status == "continued":
        status_words, said = RESULTS.get(status, "已结束"), turn_summary(latest, checkpoint, LINE)
        from covey.core import topic_first  # 话题优先: its end waits for the retry (app/project/project_loop.py RETRY_HELD).
        if topic_first.enabled() and retry_pending(latest):
            status_words += "，已排自动重试（到点接着做；这时给它加话会顶掉重试）"
    else:
        status_words, said = ("还没开工" if latest else "没有任务"), ""
    artifacts = checkpoint.get("artifacts")
    artifacts = [str(item) for item in artifacts if item] if isinstance(artifacts, list) else []
    load = topic_load(state_dir, topic_id, records)
    updated_at = board_read.ended_at(latest) if latest else 0.0
    if not updated_at and latest:
        raw_ts = latest.get("updated_at")
        if not raw_ts:
            raw_ts = latest.get("created_at")
        updated_at = epoch_seconds(raw_ts) or 0.0
    return {"topic_id": topic_id, "label": topic_label(state_dir, topic_id) or topic_id[:8],
            "title": topic_title(state_dir, topic_id) or "（没有标题）", "status": status_words,
            "said": cut(said, LINE), "artifacts": artifacts[:3],
            "live": is_live, "waiting": is_waiting,
            "ended": status in ENDED or status == "continued" or (wait is not None and wait.only_set_aside),
            "updated_at": float(updated_at),
            "turns": load["turns"], "ctx_pct": load["ctx_pct"], "ctx_tokens": load["ctx_tokens"],
            "steers": load["steers"], "queued": load["queued"], "running_minutes": load["running_minutes"],
            "branch": load["branch"], "heavy": load["heavy"]}


def member_rows(state_dir, record) -> list:
    return [member_row(state_dir, topic_id) for topic_id in record.get("threads") or () if isinstance(topic_id, str)]


def live_members(state_dir, record) -> list:
    """The labels of the members with a turn running or waiting for the owner."""
    return [row["label"] for row in member_rows(state_dir, record) if row["live"]]


DEPLOY_ROWS = 12  # The 合进待部署 lines a pack shows; the rest counted.


def waiting_deploys(state_dir, record) -> list:
    """部署攒批: the member topics' ended turns that merged commits (their checkpoint's ``delivery``, kept on the job record) and that no
    deploy came after, oldest first: [{label, commits, checked, ended}]. A turn whose delivery says it deployed covers every turn that ended
    before it started (a deploy takes the trunk as it is), whichever topic it was in."""
    rows, deploys = [], []
    for topic_id in record.get("threads") or ():
        if not isinstance(topic_id, str):
            continue
        label = topic_label(state_dir, topic_id) or topic_id[:8]
        for job in topic_job_records(state_dir, topic_id):
            if job.get("status") not in ENDED and job.get("status") != "continued":
                continue
            delivery = checkpoint_delivery({"delivery": job.get("delivery")})
            if not delivery:
                continue
            if deployed(delivery):
                deploys.append(epoch_seconds(job.get("created_at")) or 0)
            elif delivery_commits(delivery):
                rows.append({"label": label, "commits": delivery_commits(delivery), "checked": checked(delivery),
                             "ended": epoch_seconds(job.get("updated_at")) or 0})
    last = max(deploys, default=0)
    return sorted((row for row in rows if row["ended"] > last), key=lambda row: row["ended"])


def deploy_block(state_dir, record) -> str:
    """The pack's 合进待部署 (TOOL_RULES 部署先看记忆: the owner's own word to deploy what merges, else 部署攒批), '' when
    nothing waits."""
    rows = waiting_deploys(state_dir, record)
    if not rows:
        return ""
    lines = [f"- {row['label']} · " + " ".join(short_commit(c) for c in row["commits"][:4])
             + (f" 等 {len(row['commits'])} 个提交" if len(row["commits"]) > 4 else "")
             + f" · {'已自检' if row['checked'] else '未自检'} · {stamp(row['ended'])} 合进" for row in rows[-DEPLOY_ROWS:]]
    more = f"（另有更早的 {len(rows) - DEPLOY_ROWS} 轮没列）" if len(rows) > DEPLOY_ROWS else ""
    return (f"合进待部署（{len(rows)} 轮还没部署，怎么办见规则的“部署先看记忆”）{more}：\n" + "\n".join(lines))


def thread_line(row, compact=False) -> str:
    # Volatile live metrics (elapsed minutes, active steers, queued turns) only appear on live rows so ended rows keep stable digests for pack_sent dedup.
    status = row["status"]
    if row.get("live") and not row.get("waiting") and row.get("running_minutes", 0) >= 1:
        status = f"{status} {row['running_minutes']} 分"
    if compact:
        parts = [f"{row['label']} · {cut(row['title'], 24)} · {status}"]
        if row["said"]:
            parts.append(cut(row["said"], 48))
        return "- " + " · ".join(parts)
    parts = [f"{row['label']} · {cut(row['title'], 40)} · {status}"]
    if row.get("turns", 0) >= 2:
        parts.append(f"{row['turns']} 轮")
    ctx_pct = row.get("ctx_pct")
    if ctx_pct is not None and ctx_pct >= 20:
        parts.append(f"上下文 {ctx_pct}%")
    elif ctx_pct is None and row.get("ctx_tokens", 0) >= 100_000:
        parts.append(f"上下文 {row['ctx_tokens'] // 1000}k")
    if row.get("live"):
        if row.get("steers", 0) > 0:
            parts.append(f"本轮补充 {row['steers']}")
        if row.get("queued", 0) > 0:
            parts.append(f"排队 {row['queued']}")
    if row.get("branch"):
        parts.append(f"分支 {row['branch']}")
    if row.get("heavy"):
        parts.append("较重，新事另开")
    if row["said"]:
        parts.append(row["said"])
    if row["artifacts"]:
        parts.append("交付：" + "；".join(row["artifacts"]))
    return "- " + " · ".join(parts)


RELAYED_NOTE = "（结论已由 Bridge 直接发给用户，不要再转述）"


def receipt_line(item) -> str:
    return f"- {stamp(item.get('at'))} {item.get('kind') or '回执'}" + (
        f"（{topic_label_of(item)}）" if item.get("thread") else "") + f"：{item.get('text') or ''}" + (
        RELAYED_NOTE if item.get("relayed") is True else "")


def topic_label_of(item) -> str:
    return str(item.get("label") or str(item.get("thread"))[:8])


def lead_goal(record) -> str:
    """The goal the lead wrote with project_goal (app/project/project_tools.py), '' before it did."""
    found = record.get("lead_goal") if isinstance(record.get("lead_goal"), dict) else {}
    return " ".join(str(found.get("text") or "").split())


def lead_background(record) -> str:
    """The background the lead wrote with project_goal's ``background`` (app/project/project_tools.py), '' before it did."""
    found = record.get("lead_background") if isinstance(record.get("lead_background"), dict) else {}
    return " ".join(str(found.get("text") or "").split())


LEAD_MEMORY_HEAD = "专项记忆（每一轮都带，和专项的话题读到的是同一份）："

# The pack's memory with COVEY_MEMORY on (T908 M5): the store's three kinds (core/memstore.py), named as every other reader
# names them, each in the lead's own room (the member topics' turns carry 1200 characters of decisions and 5 notes; the lead,
# who answers for the project, keeps the three parts' 1000, 1000 and 800 of core/memory.py PART_LIMITS). The 规矩 and 决定
# are the pack's memory, versioned (``MEMORY_SAME``); the 资料 are what the questions handed to the lead and the owner's words
# of the turn find (the project's name and goal when there are neither), said each turn, never part of the version.
RULE_ROOM, DECISION_ROOM, NOTE_ROOM = (core_memory.PART_LIMITS[part] for part in core_memory.PARTS)
DECISION_LINE = 360  # Characters of one decision the room counts (app/memory/memory_turn.py DECISION_LINE).
STORE_HEAD = "专项记忆（每一轮都带；规矩和专项的话题读到的是同一份；每行末尾 [] 里是短码）："
STORE_RULES = "规矩（照做；标“负责人记的”是你整理的，不是用户原话，和用户的话冲突时让路）："
STORE_DECISIONS = "用户的决定（用户答过的题，一题一条，只管那道题问的范围；换了批次、目标或扩大范围要重新问）："
STORE_NOTES = "和这一轮相关的资料（参考；标“负责人记的”不能单独作为替用户答题的依据）："
STORE_VOIDED = "上一轮之后作废、不再适用的（之前带过，现在不要再照着做）："
SOURCELESS = "（无出处）"  # The owner's line with no origin the Bridge took it in by: never the ground of an answer alone.


def _sourced(entry) -> bool:
    origin = entry.origin if isinstance(entry.origin, dict) else {}
    return any(origin.get(key) for key in turn_source.ORIGIN_KEYS)


def store_line(entry, *, new=False, where="") -> str:
    """"- 正文（负责人记的） [R7K2M]": one entry as the pack says it, the short code at the end as every memory block puts it
    (app/prompts.py memory_entry_line), what project_memory_revise takes and
    project_answer's evidence names (app/project/triage.py grounds); ``where`` what else is said of it (a decision's topic and day)."""
    tags = [part for part in (where, "负责人记的" if entry.said != "owner" else "",
                              SOURCELESS[1:-1] if entry.said == "owner" and not _sourced(entry) else "", "新" if new else "")
            if part]
    limit = DECISION_LINE if entry.kind == "decision" else TEXT
    text = entry.text if len(entry.text) <= limit else entry.text[:limit - 1] + "…"
    return f"- {text}" + (f"（{' · '.join(tags)}）" if tags else "") + f" [{entry.code or entry.ref}]"


def _asked_where(state_dir, entry, numbers) -> str:
    from covey.core.topics import topic_number

    asked = str((entry.origin or {}).get("topic_key") or "")
    if asked and asked not in numbers:
        try:
            numbers[asked] = topic_number(state_dir, asked)
        except (OSError, ValueError):
            numbers[asked] = 0
    parts = [f"T{numbers[asked]}" if numbers.get(asked) else "", stamp(entry.at, "%m-%d") if entry.at else ""]
    return " · ".join(part for part in parts if part)


def store_decisions(state_dir, project_id) -> list:
    """The decisions the pack may carry: the project's in force, the newest first, a question once (app/memory/memory_turn.py
    decisions_of)."""
    from covey.core import memstore

    seen, out = set(), []
    found = memstore.entries(state_dir, scope="project", owner_key=project_id, kinds=("decision",))
    for entry in sorted(found, key=lambda e: (-e.at, e.ref)):
        question = (str((entry.origin or {}).get("topic_key") or ""), entry.title)
        if question in seen:
            continue  # The same question answered again: the newer answer holds.
        seen.add(question)
        out.append(entry)
    return out


def _fit(entries, room, size) -> tuple[list, list, int]:
    """(taken, left, characters used) of ``entries`` in their order while ``room`` holds them: one that does not fit is
    left, a smaller one after it may still fit (app/memory/memory_turn.py pick_rules)."""
    taken, left, used = [], [], 0
    for entry in entries:
        if used + size(entry) <= room:
            taken.append(entry)
            used += size(entry)
        else:
            left.append(entry)
    return taken, left, used


def _decision_size(entry) -> int:
    return min(len(entry.text), DECISION_LINE)


def _text_size(entry) -> int:
    return len(entry.text)


def store_rooms(rules, decisions, notes) -> tuple:
    """((rules carried, rules past the room), (decisions carried, how many left), notes carried): each part in its own
    room first (RULE_ROOM, DECISION_ROOM, NOTE_ROOM), then what the three leave unused lent to what they left out, part
    after part (rules, decisions, notes: core/memory.py SPARE_ORDER), the notes never above core/memory.py REFERENCE_CAP in
    all, as the lead's pack always lent it. ``rules`` in the order the room goes to (the owner's first, then the newest),
    ``decisions`` the newest first, ``notes`` the best first."""
    parts = [list(_fit(rules, RULE_ROOM, _text_size)), list(_fit(decisions, DECISION_ROOM, _decision_size)),
             list(_fit(notes, NOTE_ROOM, _text_size))]
    spare = sum(max(0, room - part[2]) for room, part in zip((RULE_ROOM, DECISION_ROOM, NOTE_ROOM), parts))
    for index, size in enumerate((_text_size, _decision_size, _text_size)):
        part, left = parts[index], []
        for entry in part[1]:
            cap = core_memory.REFERENCE_CAP - part[2] if index == 2 else spare
            if size(entry) <= min(spare, cap):
                spare -= size(entry)
                part[2] += size(entry)
                part[0].append(entry)
            else:
                left.append(entry)
        part[1] = left
    return (parts[0][0], parts[0][1]), (parts[1][0], len(parts[1][1])), parts[2][0]


def note_queries(state_dir, record, words="") -> list:
    """What the pack's 资料 are looked up by: each question held for the lead (the questions handed to it), the sentences
    of the owner's words of the turn (app/memory/memory_turn.py queries_of); the project's name and goal when there are neither."""
    from covey.app.memory.memory_turn import queries_of
    from covey.app.project.triage_view import held_questions

    found = []
    if triage.enabled():
        for _, row in held_questions(Path(state_dir), set(record.get("threads") or ())):
            found += [str(item.get("question") or "") for item in row.get("questions") or () if isinstance(item, dict)]
    found += queries_of(state_dir, "", words)
    if not any(query.strip() for query in found):
        found = [str(record.get("name") or ""), cut(str(record.get("goal") or lead_goal(record) or ""), 200)]
    return [query for query in dict.fromkeys(found) if query.strip()]


def store_notes(state_dir, record, queries) -> list:
    """The project's 资料 ``queries`` find (core/memory_search.py, sim ≥ its DEFAULT_TAU), the best first."""
    from covey.core import memory_search, memstore

    if not queries:
        return []
    context = {"topic": str(record.get("lead_topic_id") or ""), "project": record["id"], "owner": False,
               "kinds": ("note",), "statuses": ("active",), "tau": memory_search.DEFAULT_TAU}
    found = []
    for item in memory_search.rank_many(memory_search.index(state_dir), queries, context):
        if item["scope"] != "project" or item["owner_key"] != record["id"]:
            continue
        entry = memstore.find(state_dir, item["ref"])
        if entry is not None:
            found.append(entry)
    return found


def store_voided(state_dir, record, since) -> list:
    """The lines of the project's memory voided after ``since`` (the lead's previous turn), as the pack says them."""
    if since is None:
        return []
    rows = project_memory.entries(state_dir, record)
    rows += project_context.decision_rows(state_dir, record["id"], rows)
    codes = memory_codes(state_dir, record["id"])
    gone = [row for row in rows if row.get("deleted") and row.get("kind") != "style" and float(row["deleted"]) > since]
    return [f"- {cut(str(row.get('text') or ''), TEXT)} [{codes.get(row['id'], row.get('code', row['id']))}]" for row in gone]


def store_memory(state_dir, record, *, since=None, words="") -> tuple[list, list]:
    """(the pack's memory, its 资料) with COVEY_MEMORY on: the module's ``RULE_ROOM`` part, each in its room (``store_rooms``).
    The memory: the project's 规矩 (the owner's first, the rest by title: app/memory/memory_turn.py titles_of), the owner's
    decisions in force (``store_decisions``), what was voided since the previous turn (``store_voided``); ``since`` marks the
    lines written after it 新. The 资料: ``store_notes`` of ``note_queries``. Each [] with nothing to say."""
    from covey.app.memory import memory_turn

    found = sorted(memory_turn.scope_rules(state_dir, "project", record["id"]), key=memory_turn._room_order)
    (rules, over), (decisions, left), notes = store_rooms(
        found, store_decisions(state_dir, record["id"]),
        store_notes(state_dir, record, note_queries(state_dir, record, words)))
    rules, over = sorted(rules, key=memory_turn._rule_order), sorted(over, key=memory_turn._rule_order)
    titles, cut_off = memory_turn.titles_of(over)
    voided = store_voided(state_dir, record, since)
    fresh = (lambda entry: since is not None and entry.at > since)
    lines = []
    if rules or titles or cut_off:
        lines += [STORE_RULES, *(store_line(entry, new=fresh(entry)) for entry in rules)]
        if titles or cut_off:
            lines.append(f"还有 {len(titles) + cut_off} 条规矩放不下，只列标题（要用时 memory_search 看全文）："
                         + "；".join(f"{entry.code} {entry.title}" for entry in titles)
                         + (f"；另有 {cut_off} 条负责人记的" if cut_off else ""))
    if decisions:
        numbers = {}
        lines += [STORE_DECISIONS, *(store_line(entry, new=fresh(entry), where=_asked_where(state_dir, entry, numbers))
                                     for entry in decisions)]
        if left:
            lines.append(f"另有 {left} 条较早的决定没列出（用 memory_search 查）。")
    if voided:
        lines += [STORE_VOIDED, *voided]
    return lines, [STORE_NOTES, *(store_line(entry, new=fresh(entry)) for entry in notes)] if notes else []


# 协作 (COVEY_COLLAB=1): what the pack says besides, for the lead to answer for the goal and name its grounds.

CHECKLIST_EMPTY = "目标检查表：还没有。用 project_checklist 把完成标准拆成几条（每条：交付的话题、依赖、证据、缺口）。"
GAPS_HEAD = "没处理的协作缺口（处理完用 project_checklist 的 close_gaps 写怎么处理的；有它们时 project_finish 会拒绝）："
OWNER_WORDS_HEAD = "用户在专项里说过的话（最近几条，替用户答题时可以写 msg:消息 id 作依据）："
OWNER_PREFIXES = DIRECT_MESSAGE_PREFIXES  # The message ids of the owner's own words: Feishu's, web's, external channels'.
OWNER_WORDS_SHOWN = 5
OWNER_WORDS_TEXT = 240
FIRST_KINDS = (collab.RECEIPT_GAP, "question", "owner_choice", "start", "member_ask", "owner_said")  # The receipts the lead looks at first.
# Never folded into a backlog's digest (``chosen``): each is the lead's to act on (a gap to close, a question to answer, the
# owner's choice, word or start, a member's ask), and so is a member's question put to the owner (``asked``): with the
# owner's word they are what app/project/project_loop.py rechecks wakes the lead for and ``asks_block`` reads.
WHOLE_KINDS = (*FIRST_KINDS, "asked")
CONSULTS_SHOWN = 3  # The consults' receipts the inbox shows; the others are counted.


def entry_id(item) -> str:
    """The id of a project memory item (core/memory.py items: its ref is project:<project id>:<entry id>)."""
    parts = str(item.get("ref") or "").split(":", 2)
    return parts[2] if len(parts) == 3 else ""


def memory_lines(view, codes=None) -> list:
    """The memory's lines as the pack says them (app/prompts.py project_memory_lines): each carried line ends with its short
    code in [] (core/memstore.py; its entry id when ``codes``, entry id -> code, has none), what project_memory_revise takes
    and project_answer's evidence names (app/project/triage.py grounds)."""
    codes = codes or {}
    parts = {part: {**room, "kept": [{**item, "tail": f" [{codes.get(entry_id(item)) or entry_id(item)}]"}
                                     for item in room["kept"]]}
             for part, room in view["parts"].items()}
    return project_memory_lines({**view, "parts": parts})


def memory_codes(state_dir, project_id) -> dict:
    """entry id -> short code of every line of the project's memory (core/memstore.py, a line without one gets it now); {} when
    they cannot be read (the pack says the ids then)."""
    from covey.core import memstore

    try:
        return {entry.ref.rsplit(":", 1)[-1]: entry.code
                for entry in memstore.entries(state_dir, scope="project", owner_key=project_id, statuses=None) if entry.code}
    except Exception:  # noqa: BLE001 - the ids then
        return {}


def owner_message(record) -> bool:
    """Whether the job ``record`` began with the owner's own words as the Bridge took them in (his Feishu message, his words on
    the web page, or an external channel message) and of a source whose words are his (core/turn_source.py owner_words)."""
    return is_owner_direct_message_id(record.get("message_id")) and turn_source.behavior(record).owner_words


def owner_word_lines(state_dir, record) -> list:
    """The owner's own words in the lead's topic, and those the butler handed the lead (the project record's ``relayed``,
    app/butler/butler_projects.py project_send, WAVE12 C2: his message in the butler's chat, his words), the newest first (at most
    OWNER_WORDS_SHOWN), each naming itself as project_answer's evidence does: msg:<message id>."""
    lead = str(record.get("lead_topic_id") or "")
    jobs = topic_job_records(state_dir, lead) if lead else []
    owners = [job for job in jobs if owner_message(job)]
    if lead and len(owners) < OWNER_WORDS_SHOWN:  # A lead quiet a month has them in jobs/archive/: its newest TURNS_KEPT turns say.
        hot = {job.get("key") for job in jobs}
        owners += [job for job in islice(topic_turns(state_dir, lead), job_archive.TURNS_KEPT)
                   if job.get("key") not in hot and owner_message(job)]
    rows = [(epoch_seconds(job.get("created_at")) or 0, str(job["message_id"]), job.get("user_text"), "", "") for job in owners]
    seen = {row[1] for row in rows}
    rows += [(float(item.get("at") or 0), str(item["message_id"]), item.get("text"), "（管家转来）",
              str(item.get("request_file") or ""))
             for item in record.get("relayed") or () if isinstance(item, dict) and item.get("message_id")
             and is_owner_direct_message_id(item["message_id"]) and item["message_id"] not in seen]
    rows.sort(key=lambda row: row[0], reverse=True)
    return [f"- msg:{message} · {stamp(at)} · {via}{cut(text, OWNER_WORDS_TEXT)}"
            + (f"（完整原文见 {req_file}）" if req_file else "")
            for at, message, text, via, req_file in rows[:OWNER_WORDS_SHOWN]]


def origin_pointer_lines(record) -> list:
    """Lossless pointers to kickoff full-text file, recent relayed messages (and their full-text files), and
    deduplicated attachment paths for session creation or rebuild."""
    from covey.core.attachments import attachments_from_dicts

    row = {"origin": None, "relayed": (), **record}
    raw_origin = row["origin"]
    origin = {"request_file": "", "attachments": (), **(raw_origin if isinstance(raw_origin, dict) else {})}
    lines, att_paths = [], []
    req_file = str(origin["request_file"] or "")
    if req_file:
        lines.append(f"- 建专项原话全文：`{req_file}`")
    for item in attachments_from_dicts(origin["attachments"]):
        if item.path and item.path not in att_paths:
            att_paths.append(item.path)
    triage_on = triage.enabled()
    for relayed_row in (row["relayed"] or ())[-OWNER_WORDS_SHOWN:]:
        if not isinstance(relayed_row, dict):
            continue
        item_row = {"text": "", "full": "", "at": 0, "attachments": (), "request_file": "", **relayed_row}
        relayed_file = str(item_row["request_file"] or "")
        if not triage_on:
            text = str(item_row["text"] or item_row["full"] or "").strip()
            if text:
                suffix = f"（完整原文见 `{relayed_file}`）" if relayed_file else ""
                lines.append(f"- [转交 · {stamp(item_row['at'])}] {cut(text, OWNER_WORDS_TEXT)}{suffix}")
        elif relayed_file:
            lines.append(f"- [转交全文 · {stamp(item_row['at'])}] `{relayed_file}`")
        for item in attachments_from_dicts(item_row["attachments"]):
            if item.path and item.path not in att_paths:
                att_paths.append(item.path)
    if att_paths:
        shown_paths = "、".join(f"`{p}`" for p in att_paths[-10:])
        more = f"（共 {len(att_paths)} 个，列最近 10 个）" if len(att_paths) > 10 else ""
        lines.append(f"- 已留底附件路径：{shown_paths}{more}")
    return lines


BRIEF_EMPTY = "还没写简报：project_goal 写背景，project_checklist 的 actions 拆 3–8 个动作"
BRIEF_BACKGROUND = 120  # Characters of the background the pack says, once, in a new session.
BRIEF_UNMET = 5  # Items an action's line names as not met; the others are counted.
BRIEF_UNMAPPED = 8  # Topics the pack names as on no item; the others are counted.


def topic_states(rows) -> dict:
    """Topic id -> what core/project_actions.py ``state`` reads of it, from ``member_rows``: its turn waits for the owner, runs
    (or queues), or neither."""
    return {row["topic_id"]: project_actions.WAITING if row["waiting"] else project_actions.RUNNING if row["live"]
            else project_actions.ENDED for row in rows}


def id_list(ids, shown) -> str:
    """``ids`` joined, at most ``shown`` of them, the rest counted."""
    return "、".join(ids[:shown]) + (f" 等 {len(ids)} 条" if len(ids) > shown else "")


def brief_block(state_dir, record, rows, *, full, detail=False) -> str:
    """The 简报 as the pack says it (core/project_actions.py), short: the background (``full``: a new session only, cut to
    BRIEF_BACKGROUND), an action a line (id, title, what it reads as, the items not met, the lead's line; one that reads 做完 only
    that), the topics that are on no item. ``detail``: for the tool's answer, the whole background and each action with its
    items and topics. A record with no background and no action gets one line asking for them. ``rows``: ``member_rows``."""
    background, actions = lead_background(record), project_actions.items(record)
    if not background and not actions:
        return BRIEF_EMPTY
    entries = project_checklist.items(record)
    by_id = {item["id"]: item for item in entries}
    states = topic_states(rows)
    labels = {row["topic_id"]: row["label"] for row in rows}
    live = [action for action in actions if action["state"] != project_actions.DROPPED]
    dropped = len(actions) - len(live)
    out = [f"简报（{len(live)} 个动作{f'，另有 {dropped} 个不做了' if dropped else ''}）：" if actions else "简报："]
    if full and background:
        out.append("背景：" + (background if detail else cut(background, BRIEF_BACKGROUND)))
    elif full:
        out.append("背景：还没写（project_goal 的 background）")
    if not actions:
        out.append("动作：还没写（project_checklist 的 actions 拆 3–8 个）")
    for action in live:
        found = project_actions.state(action, entries, states)
        parts = [f"{action['id']} {action['title']}", project_actions.STATE_WORDS[found]]
        if found != project_actions.DONE:
            unmet = [item_id for item_id in action["items"] if item_id in by_id and by_id[item_id]["state"] not in project_checklist.MET]
            if unmet:
                parts.append("没满足 " + id_list(unmet, BRIEF_UNMET))
            if action["note"]:
                parts.append("现状：" + action["note"])
        if detail:
            parts.append("条目 " + ("、".join(action["items"]) or "没有"))
            parts.append("话题 " + ("、".join(labels.get(topic) or topic[:8] for topic in action["topics"]) or "没有"))
        out.append("- " + " · ".join(parts))
    loose = project_actions.unmapped(record)
    if loose:
        names = [labels.get(topic) or topic[:8] for topic in loose]
        out.append("还没挂到条目上的话题：" + "、".join(names[:BRIEF_UNMAPPED]) + (f" 等 {len(names)} 个" if len(names) > BRIEF_UNMAPPED else ""))
    return "\n".join(out)


def delivering(item) -> str:
    """The topic that delivers ``item``: its ``topic``, or, with none named, the first that took part (``topics``); '' with neither."""
    return (project_checklist.topics_of(item) or [""])[0]


def checklist_block(state_dir, record, rows, detail=False, full=True, *,
                    met_limit=None, keep_ids=(), compact_met=False, open_gaps=None) -> str:
    """The 目标检查表 and the 协作 gaps not dealt with, as the pack says them (core/project_checklist.py): the items with no short
    title under the head (``UNTITLED_HEAD``), an item a line (its id, state, short title or ``NO_TITLE_MARK``, criterion, the
    topic that delivers it and how that topic is, what it waits on, the evidence, the gap); then what to
    look into: an item met while one it needs is not, an item not met whose topic has ended (its claim is to be checked
    against the criterion); then the open gaps. ``rows``: ``member_rows``. ``detail``: for the tool's answer, an item says the
    other topics on it too (``topics``), what a ``topics`` of a change replaces. The topic an item's line names is ``delivering``.
    ``full`` false (a resumed session, which has had them whole): the items met fold into one line of their ids (W2-C).
    ``met_limit``: cap the number of satisfied items expanded in full (keeping newest plus ``keep_ids`` and conflict rows);
    older satisfied items fold into one summary line pointing to ``project_checklist``."""
    entries = project_checklist.items(record)
    out = []
    if entries:
        by_topic = {row["topic_id"]: row for row in rows}
        states = {item["id"]: item["state"] for item in entries}
        met_entries = [(idx, item) for idx, item in enumerate(entries) if item["state"] in project_checklist.MET]
        missing = project_checklist.untitled(entries)
        out.append(f"目标检查表（{len(entries)} 条：{len(met_entries)} 条满足或不做了，{len(entries) - len(met_entries)} 条没满足）：")
        if missing:
            out.append(UNTITLED_HEAD.format(n=len(missing), ids=id_list(missing, FOLDED_SHOWN)))
        conflict_rows = project_checklist.conflicts(record)
        folded: list[str] = []
        fold_line = ""
        if not detail and not full:
            folded = [item["id"] for _, item in met_entries]
            if folded:
                fold_line = f"- 满足或不做了：{id_list(folded, FOLDED_SHOWN)}（续接的会话里只列 id）"
        elif met_limit is not None and len(met_entries) > max(0, met_limit):
            kept_met = set(keep_ids)
            if met_limit > 0:
                kept_met |= {item["id"] for item, _ in conflict_rows}
                ranked = sorted(
                    met_entries,
                    key=lambda pair: (float(pair[1]["done_at"] if pair[1]["done_at"] else pair[1]["at"]), pair[0]),
                    reverse=True,
                )
                kept_met |= {item["id"] for _, item in ranked[:met_limit]}
            folded = [item["id"] for _, item in met_entries if item["id"] not in kept_met]
            if folded:
                prefix = "更早满足或不做了" if len(folded) < len(met_entries) else "满足或不做了"
                fold_line = f"- {prefix}（{len(folded)} 条）：{id_list(folded, FOLDED_SHOWN)}（要查明细用 project_checklist）"
        if fold_line:
            out.append(fold_line)
        folded_set = set(folded)
        keep_set = set(keep_ids)
        for item in entries:
            if item["id"] in folded_set:
                continue
            topic = delivering(item)
            row = by_topic.get(topic)
            if compact_met and item["state"] in project_checklist.MET and item["id"] not in keep_set:
                parts = [item["id"], project_checklist.STATE_WORDS[item["state"]],
                         f"「{item['title']}」" if item["title"] else cut(item["criterion"], 24),
                         (f"{row['label'] if row else topic_label(state_dir, topic) or topic[:8]}"
                          if topic else "无话题")]
                if item["evidence"]:
                    parts.append("证据：" + cut(item["evidence"], 80))
                out.append("- " + " · ".join(parts))
                continue
            parts = [item["id"], project_checklist.STATE_WORDS[item["state"]],
                     f"「{item['title']}」" if item["title"] else NO_TITLE_MARK, item["criterion"],
                     (f"{row['label'] if row else topic_label(state_dir, topic) or topic[:8]}"
                      f"（{row['status'] if row else '不在专项里了'}）") if topic else "还没有话题"]
            others = [each for each in project_checklist.topics_of(item) if each != topic]
            if detail and others:
                parts.append("参与的话题 " + "、".join(by_topic[each]["label"] if each in by_topic else topic_label(state_dir, each) or each[:8]
                                                    for each in others))
            if item["needs"]:
                parts.append("依赖 " + "、".join(f"{need}（{project_checklist.STATE_WORDS.get(states.get(need), '不在了')}）"
                                               for need in item["needs"]))
            parts += [f"{name}：{item[key]}" for key, name in (("evidence", "证据"), ("gap", "缺口")) if item[key]]
            out.append("- " + " · ".join(parts))
        for item, waiting in conflict_rows:
            out.append(f"⚠️ {item['id']} 标了{project_checklist.STATE_WORDS[item['state']]}，但它依赖的 {'、'.join(waiting)} "
                       "还没满足：核对是不是冲突，或漏了前置结果。")
        for item in entries:
            row = by_topic.get(delivering(item))
            if item["state"] not in project_checklist.MET and row and row["ended"]:
                out.append(f"⚠️ {row['label']} 已经结束（{row['status']}），它交付的 {item['id']} 还没满足："
                           "对照这条标准核对它的交付和证据，缺什么就让它返工。")
    else:
        out.append(CHECKLIST_EMPTY)
    gaps_list = project_checklist.gaps(record, inbox_items(state_dir, record["id"])) if open_gaps is None else open_gaps
    if gaps_list:
        out += [GAPS_HEAD, *(f"- {gap['id']} · {stamp(gap['at'])} · {cut(gap['text'], 200)}" for gap in gaps_list)]
    return "\n".join(out)


UNLOCKS_SHOWN = 4  # The items a delivery says it unlocks.
# An item with no short title (core/project_checklist.py untitled: one from before titles were asked for): marked in its
# line, and counted in the head with its id (a met one folds into the ids), so the lead gives each one the next time it
# edits the checklist, with no message of its own (T1003). The web page cuts a name from the criterion until then.
NO_TITLE_MARK = "（缺短标题）"
UNTITLED_HEAD = (f"缺短标题 {{n}} 条（{{ids}}），下次改检查表时一并补上 title（不超过 {project_checklist.SHORT} 字，"
                 "网页上就用它叫这一条）。")
FOLDED_SHOWN = 30  # The ids of the items met a resumed session's checklist folds into one line.


def unlock_words(entries, mine) -> str:
    """What the items ``mine`` (ids) not met yet would let begin, the items that wait on them directly (core/project_checklist.py
    unlocks): '；满足后 c15 可开始、c16 还在等 c4', or ''. Only the next step: what lies further on is the checklist's."""
    found = project_checklist.unlocks(entries, mine)
    words = [f"{item_id} " + (f"还在等 {'、'.join(waits)}" if waits else "可开始") for item_id, waits in found[:UNLOCKS_SHOWN]]
    if len(found) > UNLOCKS_SHOWN:
        words.append(f"另有 {len(found) - UNLOCKS_SHOWN} 条")
    return "；满足后 " + "、".join(words) if words else ""


def _member_ask_lines(state_dir, item) -> list[str]:
    """Structured detail lines appended under a ``member_ask`` receipt in ``inbox_block``: background, attachment paths
    and explicit back-link note from its ``butler-asks`` record."""
    if item.get("kind") != butler_asks.MEMBER_ASK_KIND:
        return []
    ask_key = str(item.get("job") or "")
    if not ask_key:
        return []
    mine = read_object(butler_asks.ask_record_path(Path(state_dir), ask_key, butler_asks.TARGET_LEAD))
    if not mine or mine.get("target") != butler_asks.TARGET_LEAD:
        return []
    lines = []
    bg = str(mine.get("background") or "").strip()
    if bg:
        lines.append("  补充背景：" + cut(" ".join(bg.split()), 500))
    atts = [row for row in mine.get("attachments") or () if isinstance(row, dict) and row.get("path")]
    if atts:
        shown = "、".join(f"`{row['path']}`" for row in atts[:6])
        more = f"（共 {len(atts)} 个，列前 6 个）" if len(atts) > 6 else ""
        lines.append(f"  随附附件路径：{shown}{more}")
    if mine.get("back") and turn_source.enabled():
        label = topic_label_of(item)
        lines.append(f"  交回要求：用 project_topic_start 或 project_topic_send 派出话题后，做完 Bridge 会自动把结论交回 {label}。")
    return lines


def inbox_block(state_dir, receipts, record) -> str:
    """The inbox as the pack says it. With 协作 on (COVEY_COLLAB=1) in groups, each in the order it came: what to look at
    first (a 协作 gap, a question, the owner's choice or word, a start, a member_ask), the topics' deliveries (``thread_end``, with the
    items of the 目标检查表 a topic delivers that are not met yet), the rest, and last the consults' receipts, folded (the
    newest CONSULTS_SHOWN and a count: they wake nobody, and their integrator delivers); off, a line each as before. Either
    way the backlog the turn took folded (``Taken.folded``) follows as a digest (``backlog_lines``), and the receipts it was
    not given (``Taken.left``) are counted last."""
    head = "自上次唤醒以来的收件箱："
    left = getattr(receipts, "left", 0)
    more = "".join("\n" + line for line in backlog_lines(state_dir, getattr(receipts, "folded", ())))
    more += f"\n另有 {left} 条较早的回执这一轮没给，下一轮接着给。" if left else ""
    if not receipts:
        return head + ("没有新的逐条回执。" + more if more else "没有新的。")
    if not turn_source.enabled():
        rows = []
        for item in receipts:
            rows.append(receipt_line(item))
            rows.extend(_member_ask_lines(state_dir, item))
        return head + "\n" + "\n".join(rows) + more
    named = [{**item, "label": topic_label(state_dir, item["thread"]) or ""} if item.get("thread") and not item.get("label")
             else item for item in receipts]
    first = [item for item in named if item.get("kind") in FIRST_KINDS]
    ends = [item for item in named if item.get("kind") == "thread_end"]
    consults = [item for item in named if item.get("kind") == collab.RECEIPT_ANSWERED]
    rest = [item for item in named if item not in first and item not in ends and item not in consults]
    entries = project_checklist.items(record)
    open_items = [item for item in entries if item["state"] not in project_checklist.MET]
    out = [head]
    if first:
        out.append("先看：")
        for item in first:
            line = receipt_line(item)
            if item.get("kind") == collab.RECEIPT_GAP:
                line = line.replace("- ", "- ⚠️ ", 1)
            out.append(line)
            out.extend(_member_ask_lines(state_dir, item))
    if ends:
        out.append(f"话题的交付和结束（{len(ends)} 条，对照目标检查表看各覆盖了哪条）：")
        for item in ends:
            mine = [entry["id"] for entry in open_items if item.get("thread") in project_checklist.topics_of(entry)]
            out.append(receipt_line(item) + (f"（它交付的 {'、'.join(mine)} 还没满足{unlock_words(entries, mine)}）" if mine else ""))
    if rest:
        out += ["其他：", *map(receipt_line, rest)]
    if consults:
        out.append(f"协作咨询的回执（{len(consults)} 条，只供参考，不会叫醒你；汇总方会自己交付结论）：")
        out += [f"- {stamp(item.get('at'))} {cut(item.get('text'), 100)}" for item in consults[-CONSULTS_SHOWN:]]
        if len(consults) > CONSULTS_SHOWN:
            out.append(f"另有 {len(consults) - CONSULTS_SHOWN} 条更早的（要细节用 topic_read 看汇总方的话题）。")
    return "\n".join(out) + more


def backlog_lines(state_dir, folded) -> list:
    """The receipts a turn took folded (``Taken.folded``, a backlog) as the pack says them: how many, then a line a topic (its
    number, the project's own for none) with its kinds counted and when they came, the topic with the newest first,
    BACKLOG_TOPICS of them and the others counted. [] for none."""
    if not folded:
        return []
    groups = {}
    for item in folded:
        label = item.get("label") or (topic_label(state_dir, item["thread"]) if item.get("thread") else "") or "专项本身"
        groups.setdefault(label, []).append(item)
    order = sorted(groups.items(), key=lambda pair: max(receipt_order(item) for item in pair[1]), reverse=True)
    lines = [f"较早积压的 {len(folded)} 条回执（来了 {BACKLOG_SECONDS // 3600} 小时以上）这一轮按话题合并成下面几行，算你读过、"
             "不会再为它们叫醒你；各话题现在怎样以上面的话题列表为准，要细节用 topic_read 看："]
    for label, items in order[:BACKLOG_TOPICS]:
        kinds = "、".join(f"{kind} {count} 条" for kind, count in Counter(item.get("kind") for item in items).most_common())
        times = sorted(receipt_order(item)[0] for item in items)
        lines.append(f"- {label}：{kinds}（{stamp(times[0])} 至 {stamp(times[-1])}）")
    if len(order) > BACKLOG_TOPICS:
        rest = order[BACKLOG_TOPICS:]
        lines.append(f"- 另有 {len(rest)} 个话题共 {sum(len(items) for _, items in rest)} 条")
    return lines


def device_workspace(state_dir, record) -> tuple:
    """(name, value) of the project's workspace when it is on a device (COVEY_DEVICES=1, ``gpu1:/home/me/proj``): the
    workspace of the topic the project grew from, else the one it was opened with (before 用户 D2Y4T), as the lead's own would
    be. Its new topics start in the home and use the device from there (``covey device``); the lead stays here
    (app/project/projects.py step_lead: on a device it would have none of its tools), and its pack says so (``state_pack``). ('', '') for a project anywhere else, or with the switch off (then nothing is read)."""
    if not devices.enabled():
        return "", ""
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    source = read_object(topic_file(Path(state_dir), origin["topic_id"])) if origin.get("topic_id") else {}
    value = str(source.get("workdir") or origin.get("workdir") or "")
    if not devices.is_device_value(value):
        return "", ""
    return str(source.get("workspace_name") or origin.get("workspace") or ""), value


# A project opened on a device's workspace before 用户 D2Y4T: its new topics start in the home all the same (a workspace on a
# device is refused, app/butler/butler_topics.py device_refusal) and use the device from there.
DEVICE_PLACE = ("工作区：专项原来定在设备上的工作区「{name}」（{value}）；执行设备入口已下线，专项的新话题都从主目录开（开话题时不写 "
                "workspace），开好后在话题里用 covey device 访问 {alias}；你自己在 Bridge 本机。")


PACK_SENT = "pack-sent.json"  # <state>/projects/<id>/: what the lead's session read of the pack (``pack_sent``).
TOPICS_LEFT = "其余 {count} 个话题和上次同步的专项状态一样（都已结束），这里不再列。"
MEMORY_SAME = "专项记忆 v{version} 没变（全文在之前的专项状态里），照它办。"
DECISIONS_NEW = "新增 {count} 条决定（之前的 {before} 条见之前的专项状态）："


def digest(text) -> str:
    """A pack part's sha12 (app/memory/rules_sent.py version)."""
    from covey.app.memory.rules_sent import version

    return version(text)


ASKS_SHOWN = 4  # Cards of the lead's own still waiting for the owner the state pack lists, the newest.
# The turn's receipts say the owner went on in a member topic (his word there, its question put to him straight): what the
# lead does with the cards above (app/project/project_loop.py rechecks wakes it for them).
WENT_ON = ("owner_said", "asked")
RECHECK_ASKS = ("用户没点这些卡，而是直接在 {where} 里接着说了话或回答了那边的提问（见收件箱）：逐张对照，"
                "他在那边已经定了、或卡已经过时的，用 project_ask_close 收掉（reason 写他在哪说的）；和那边无关的留着，不要重发。")


def asks_block(state_dir, record, receipts=()) -> str:
    """The cards the lead asked with project_ask that still wait for the owner (app/project/project_end.py lead_asks: in his 等你),
    one line each with its token, when it was asked and its questions' headers: every turn, full or not, so a card he
    settled elsewhere is closed (project_ask_close, ``CLOSE_ASK``); '' when there is none. When the turn's ``receipts`` say he
    went on in a member topic instead (WENT_ON), a last line says to check each card against it (RECHECK_ASKS)."""
    from covey.app.project.project_end import lead_asks

    rows = lead_asks(state_dir, record)[-ASKS_SHOWN:]
    if not rows:
        return ""
    lines = ["你问用户、还在等他答的问题卡（在他的“等你”里；他在别处定了或已过时的，用 project_ask_close 收掉）："]
    for row in rows:
        questions = [q for q in row.get("questions") or () if isinstance(q, dict)]
        heads = "；".join(cut(str(q.get("header") or q.get("question") or ""), 24) for q in questions[:4])
        lines.append(f"- token={row.get('token')} · {stamp(row.get('created_at'))} 问的 {len(questions)} 题：{heads}")
    went = list(dict.fromkeys(item.get("label") or topic_label(state_dir, item["thread"]) or "成员话题" for item in receipts
                              if item.get("kind") in WENT_ON and item.get("thread")))
    if went:
        lines.append(RECHECK_ASKS.format(where="、".join(went)))
    return "\n".join(lines)


HANDOVER_PHASE_WORDS = {
    "queued": "排队中",
    "running": "处理中",
    "waiting_user": "等用户确认",
    "done": "已处理",
    "failed": "未完成",
}


def handovers_block(state_dir, record) -> str:
    """In-flight and recent (24h) butler handovers belonging to this project (lead or member topics), with explicit
    anti-duplication rules so the lead never opens duplicate question cards or duplicate topics while the butler is
    still handling or waiting for confirmation."""
    rows = butler_asks.project_handovers(state_dir, record)
    if not rows:
        return ""
    lines = ["本专项近期的转交管家记录（管家正在排队、处理或等用户确认的，不要再发问题卡催促或重复开话题；已开出话题的直接跟进现有话题，确认失败了再按需由本专项接手）："]
    for row in rows:
        phase = str(row.get("phase") or "queued")
        detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
        status_text = HANDOVER_PHASE_WORDS.get(phase, phase)
        if phase == "waiting_user":
            headers = [str(h) for h in detail.get("headers") or () if h]
            if headers:
                status_text += "：「" + "；".join(headers[:2]) + "」"
        elif phase == "done":
            opened_text = butler_asks.format_opened_topics(detail.get("opened") or ())
            if opened_text:
                status_text += f"（{opened_text}）"
        elif phase == "failed":
            reason = str(detail.get("reason") or "").strip()
            if reason:
                status_text += f"（{cut(reason, 48)}）"
        back_tag = " · 要求交回" if row.get("back") else ""
        lines.append(f"- {row['source']} · {stamp(row.get('at'))} 转给管家 · {status_text}{back_tag} · {row['ask']}")
    more = getattr(rows, "more", 0)
    if more:
        lines.append(f"- 另有 {more} 条近期转交记录未列出")
    return "\n".join(lines)


_FOLD_TRIM_ORDER = (
    "struck", "library", "notes", "decisions", "origin_pointers",
    "owner_words", "memory", "brief", "reopened", "topics", "checklist", "deploy", "approvals",
)
_DROPPABLE_BLOCKS = frozenset({"struck", "library", "notes", "origin_pointers", "owner_words", "reopened"})


def _topics_block(rows, full_lines, *, sent, named, attention, ended_limit, compact=False) -> str:
    """Render the project's topic list, keeping live, inbox-named, attention and newest ended topics."""
    if not rows:
        return "话题（还没有）："
    unchanged_ids: set[str] = set()
    if isinstance(sent, dict) and isinstance(sent.get("topics"), dict):
        unchanged_ids = {
            row["topic_id"] for row in rows
            if not row["live"] and row["ended"] and row["topic_id"] not in named
            and sent["topics"].get(row["topic_id"]) == digest(full_lines[row["topic_id"]])
        }
    candidates = [row for row in rows if row["topic_id"] not in unchanged_ids]
    priority_ids = {
        row["topic_id"] for row in candidates
        if row["live"] or not row["ended"] or row["topic_id"] in named or row["topic_id"] in attention
    }
    other_ended = [(idx, row) for idx, row in enumerate(candidates) if row["topic_id"] not in priority_ids]
    folded_ended = 0
    kept_ids = set(priority_ids)
    if ended_limit is not None and len(other_ended) > max(0, ended_limit):
        ranked = sorted(other_ended, key=lambda pair: (float(pair[1].get("updated_at") or 0.0), pair[0]), reverse=True)
        kept_ids |= {row["topic_id"] for _, row in ranked[:max(0, ended_limit)]}
        folded_ended = len(other_ended) - max(0, ended_limit)
    else:
        kept_ids |= {row["topic_id"] for _, row in other_ended}
    shown = [row for row in candidates if row["topic_id"] in kept_ids]
    rendered = [thread_line(row, compact=True) if compact else full_lines[row["topic_id"]] for row in shown]
    parts = [f"话题（{len(rows)} 个，{sum(1 for row in rows if row['live'])} 个没结束）：", *rendered]
    if unchanged_ids:
        parts.append(TOPICS_LEFT.format(count=len(unchanged_ids)))
    if folded_ended:
        parts.append(f"另有 {folded_ended} 个更早结束的话题已折叠（查历史话题用 topics_list 或 topics_search，看明细用 topic_read）。")
    return "\n".join(parts)


def _trim_foldable_blocks(blocks: list[tuple[str, str]], budget_bytes: int) -> list[tuple[str, str]]:
    """Trim lower-priority foldable state blocks on line boundaries so their UTF-8 size fits ``budget_bytes``."""
    out = [(name, text) for name, text in blocks if text]
    total = len("\n\n".join(text for _, text in out).encode("utf-8"))
    if total <= budget_bytes:
        return out
    index_by_name = {name: idx for idx, (name, _) in enumerate(out)}
    for name in _FOLD_TRIM_ORDER:
        if total <= budget_bytes:
            break
        idx = index_by_name.get(name)
        if idx is None or not out[idx][1]:
            continue
        text = out[idx][1]
        cur_bytes = len(text.encode("utf-8"))
        over = total - budget_bytes
        target_bytes = max(0, cur_bytes - over)
        if name in _DROPPABLE_BLOCKS and target_bytes < 160:
            out[idx] = (name, "")
        else:
            lines = text.splitlines()
            if len(lines) <= 1:
                if name in _DROPPABLE_BLOCKS:
                    out[idx] = (name, "")
                else:
                    continue
            else:
                kept = [lines[0]]
                used = len(lines[0].encode("utf-8"))
                reserve = 72
                for line in lines[1:]:
                    need = len(line.encode("utf-8")) + 1
                    if used + need + reserve > target_bytes:
                        break
                    kept.append(line)
                    used += need
                omitted = len(lines) - len(kept)
                if omitted > 0:
                    kept.append(f"- …（按预算折叠了其余 {omitted} 行）")
                out[idx] = (name, "\n".join(kept))
        total = len("\n\n".join(part for _, part in out if part).encode("utf-8"))
    return [(name, text) for name, text in out if text]


def state_pack(state_dir, record, key, *, full, receipts=None, since=None, sent=None, keep=None,
               words="", budget=None) -> str:
    """The pack at the head of the lead's turn ``key``. ``full``: the whole of it (a new session); else the parts that
    change between turns (members, memory, style, inbox, decisions), the goal being in the session already.
    ``receipts``: the inbox's items when the caller has taken them. The memory is the store's 规矩 and 决定 in the lead's own
    room and the 资料 the questions handed to it and ``words`` (the owner's words of the turn) find (``store_memory``, T908
    M5); with COVEY_MEMORY off core/memory.py project_view's, as a member topic reads it then. ``since`` the lead's previous
    turn's start (a resumed session: what was voided since then is said); with the triage on, the owner's own
    words (``owner_word_lines``: grounds project_answer may name, W0-2). With 协作 on (COVEY_COLLAB=1) also
    the 简报 (``brief_block``: its background in a new session only), the 目标检查表 and the open 协作 gaps (``checklist_block``:
    a resumed session's items met in one line; a new session folds older satisfied items past ``MET_CHECKLIST_SHOWN``) and
    the inbox in groups (``inbox_block``), in a new session and a resumed one. A resumed session gets what the library has new
    since its previous turn began (``library_added``), and a turn after one the owner stopped the receipts that one had taken
    (``stopped_block``).

    ``sent`` (a resumed session's, app/memory/rules_sent.py: what it read of the pack before, ``pack_sent``): three parts only say
    what changed (WAVE12 C9): the topics, only those not ended, whose line changed or that a receipt of this turn names,
    the rest counted; the memory, only its version when that did not change; the decisions, only the new ones. ``keep``: a
    dict given gets what this pack says of those three (``topics``, ``memory``, ``decisions``), for ``pack_sent``.
    ``budget`` (``PackBudget`` or byte int): bounds foldable state blocks while always preserving questions, handovers,
    stopped receipts and inbox intact, logging any budget-driven trimming."""
    style = style_of(record)
    if receipts is None:
        receipts = take_receipts(state_dir, record["id"], key)
    collab_on = turn_source.enabled()
    header_parts = [f"[专项状态：{record.get('name') or record['id']}]"]
    if full:
        header_parts.append("目标和完成标准：\n" + (record.get("goal") or "（用户没有写目标：第一轮先问清楚，或按专项名推断）")
                            + ("\n你写下的（project_goal）：" + lead_goal(record) if lead_goal(record) else ""))
    if not lead_goal(record):
        header_parts.append("（还没用 project_goal 写专项的目标：这一轮写一句给用户看的，说清要做成什么、做到什么算完）")
    if full:
        name, value = device_workspace(state_dir, record)
        if value:
            header_parts.append(DEVICE_PLACE.format(name=name or value, value=value, alias=value.split(":", 1)[0]))
    header_block = "\n\n".join(header_parts)

    rows = member_rows(state_dir, record)
    full_lines = {row["topic_id"]: thread_line(row) for row in rows}
    named = {str(item.get("thread") or "") for item in receipts or () if isinstance(item, dict) and item.get("thread")}
    open_gaps = project_checklist.gaps(record, inbox_items(state_dir, record["id"])) if collab_on else []
    attention: set[str] = set()
    if collab_on:
        for item in project_checklist.items(record):
            if item["state"] not in project_checklist.MET:
                attention.update(project_checklist.topics_of(item))
        attention.update(str(gap.get("thread") or "") for gap in open_gaps if gap.get("thread"))
    brief_text = brief_block(state_dir, record, rows, full=full) if collab_on else ""
    waiting = deploy_block(state_dir, record)
    # Which repositories and devices running topics write now (core/occupancy.py): read before a new topic is opened, so
    # the same work is not started twice and a clash is seen; one line, every turn (it changes between turns).
    occupied = occupancy.summary_of(state_dir)
    granted = project_approvals.active_lines(record)
    approvals_text = ("高危授权（用户在问题卡上同意的，派活时用 approval 带上）：\n" + "\n".join(granted)) if granted else ""

    notes = []
    if core_memory.enabled():  # The store's three kinds (T908 M5); off, the three parts every reader read before.
        memory, notes = store_memory(state_dir, record, since=None if full else since, words=words)
        head = STORE_HEAD
    else:
        mem_rows = project_memory.entries(state_dir, record)
        view = core_memory.project_view(mem_rows + project_context.decision_rows(state_dir, record["id"], mem_rows),
                                        record["id"], since=None if full else since)
        memory = memory_lines(view, memory_codes(state_dir, record["id"]) if view["parts"] else None)
        head = LEAD_MEMORY_HEAD
    memory_version = digest("\n".join(memory))
    if memory and isinstance(sent, dict) and sent.get("memory") == memory_version:
        memory_text = MEMORY_SAME.format(version=memory_version)
    elif memory:
        memory_text = head + "\n" + "\n".join(memory)
    else:
        memory_text = ""
    notes_text = "\n".join(notes) if notes else ""
    owner_words = owner_word_lines(state_dir, record) if triage.enabled() else []  # Grounds project_answer may name (W0-2).
    owner_words_text = (OWNER_WORDS_HEAD + "\n" + "\n".join(owner_words)) if owner_words else ""
    origin_text = ""
    struck_text = ""
    library_text = ""
    if full:
        origin_lines = origin_pointer_lines(record)
        if origin_lines:
            origin_text = "原始需求与转交留底（重建会话时可按路径直读全文与附件）：\n" + "\n".join(origin_lines)
        struck = project_memory.tombstones(state_dir, record)
        if struck:
            struck_text = "用户删掉的记忆（近 30 天，不要再记回去）：\n" + "\n".join(
                f"- [{row['kind']}] {row['text']}" for row in struck[-10:])
        library = library_index(state_dir, record["id"])
        if library:
            library_text = "资料库：\n" + "\n".join(f"- {line}" for line in library)
    elif since:
        library_text = library_added(state_dir, record["id"], since)
    style_text = "风格：" + "；".join(f"{name}={value}" for name, value in style.items())

    all_decisions = [row for row in record.get("decisions") or () if isinstance(row, dict) and row.get("text")]
    ids = [str(row["id"]) if row.get("id") else str(row.get("at") or "") for row in all_decisions[-DECISIONS:]]
    if isinstance(keep, dict):
        keep.update(topics={tid: digest(line) for tid, line in full_lines.items()}, memory=memory_version, decisions=ids)
    reopened = [row for row in record.get("reopened") or () if isinstance(row, dict)]
    reopened_text = ""
    if reopened and record.get("state") == projects.ACTIVE:
        last = reopened[-1]
        reopened_text = (f"重开：这个专项收过尾（{cut(str(last.get('summary') or ''), 120) or '没有写结论'}），用户 {stamp(last.get('at'))} "
                         "又在专项里说话，已重新打开：按用户的新要求接着做，做完再 project_finish。")

    # Protected sections: actionable items and inbox receipts are never folded away or truncated.
    protected = [part for part in (
        pack_block(state_dir, record),
        asks_block(state_dir, record, receipts),
        handovers_block(state_dir, record),
        stopped_block(state_dir, record, key),
        inbox_block(state_dir, receipts, record),
    ) if part]

    def build_foldable(ended_limit, met_limit, decision_limit, *,
                       compact_topics=False, compact_met=False, drop_extras=False) -> list[tuple[str, str]]:
        blocks: list[tuple[str, str]] = [
            ("header", header_block),
            ("topics", _topics_block(rows, full_lines, sent=sent, named=named, attention=attention,
                                     ended_limit=ended_limit, compact=compact_topics)),
        ]
        if collab_on:
            blocks.append(("brief", brief_text))
            blocks.append(("checklist", checklist_block(
                state_dir, record, rows, full=full, met_limit=met_limit if full else None,
                compact_met=compact_met, open_gaps=open_gaps)))
        if occupied:
            blocks.append(("occupancy", occupied + "（开新话题前看一眼：同一件事别再开一条，同仓同文件的先对齐）"))
        if waiting:
            blocks.append(("deploy", waiting))
        if approvals_text:
            blocks.append(("approvals", approvals_text))
        if memory_text:
            blocks.append(("memory", memory_text))
        if notes_text and not drop_extras:
            blocks.append(("notes", notes_text))
        if owner_words_text:
            blocks.append(("owner_words", owner_words_text))
        if origin_text:
            blocks.append(("origin_pointers", origin_text))
        if struck_text and not drop_extras:
            blocks.append(("struck", struck_text))
        if library_text and not drop_extras:
            blocks.append(("library", library_text))
        blocks.append(("style", style_text))
        if all_decisions:
            if isinstance(sent, dict) and isinstance(sent.get("decisions"), list):
                recent = all_decisions[-DECISIONS:]
                new = [row for row, ident in zip(recent, ids) if ident not in sent["decisions"]]
                if new:
                    shown_new = new[-decision_limit:] if decision_limit > 0 else []
                    if shown_new:
                        blocks.append(("decisions", DECISIONS_NEW.format(count=len(shown_new),
                                                                         before=len(recent) - len(shown_new))
                                       + "\n" + "\n".join(f"- {stamp(row.get('at'))} {row['text']}" for row in shown_new)))
            elif decision_limit > 0:
                picked = all_decisions[-decision_limit:]
                older = len(all_decisions) - len(picked)
                more = f"\n另有 {older} 条更早的决定已折叠（用 memory_search 查）。" if older > 0 else ""
                blocks.append(("decisions", f"近 {len(picked)} 条决定：\n"
                               + "\n".join(f"- {stamp(row.get('at'))} {row['text']}" for row in picked) + more))
            else:
                blocks.append(("decisions", f"决定：共 {len(all_decisions)} 条已按预算折叠（用 memory_search 查）。"))
        if reopened_text:
            blocks.append(("reopened", reopened_text))
        return [(name, text) for name, text in blocks if text]

    cfg = (budget if isinstance(budget, PackBudget)
           else PackBudget(state_bytes=budget) if isinstance(budget, int)
           else PackBudget())
    protected_bytes = sum(len(part.encode("utf-8")) + 2 for part in protected)
    budget_caps = []
    if cfg.state_bytes is not None and cfg.state_bytes > 0:
        budget_caps.append(cfg.state_bytes)
    if cfg.max_pack_bytes is not None and cfg.max_pack_bytes > 0:
        budget_caps.append(max(MIN_STATE_BUDGET_BYTES, cfg.max_pack_bytes - protected_bytes))
    state_budget = min(budget_caps) if budget_caps else 0

    blocks = build_foldable(ENDED_TOPICS_SHOWN, MET_CHECKLIST_SHOWN if full else None, DECISIONS)
    foldable_text = "\n\n".join(text for _, text in blocks)
    before_bytes = len(foldable_text.encode("utf-8"))
    trim_notice = ""
    if state_budget > 0 and before_bytes > state_budget:
        for stage in (
            (3, 2 if full else None, 3, False, True, True),
            (0, 0 if full else None, 0, True, True, True),
        ):
            blocks = build_foldable(stage[0], stage[1], stage[2],
                                    compact_topics=stage[3], compact_met=stage[4], drop_extras=stage[5])
            foldable_text = "\n\n".join(text for _, text in blocks)
            if len(foldable_text.encode("utf-8")) <= max(1024, state_budget - 240):
                break
        if len(foldable_text.encode("utf-8")) > max(1024, state_budget - 240):
            blocks = _trim_foldable_blocks(blocks, max(1024, state_budget - 240))
            foldable_text = "\n\n".join(text for _, text in blocks)
        after_bytes = len(foldable_text.encode("utf-8"))
        trimmed = max(0, before_bytes - after_bytes)
        trim_notice = (f"[状态已按预算裁剪：共裁剪 {trimmed} 字节（{before_bytes} → {after_bytes} 字节），"
                       "收件箱与本轮用户原话保持完整；历史明细用 topics_list、project_checklist、memory_search 查]")
        log_line = (f"lead state pack trimmed project={record.get('id', '')} job={key} "
                    f"before={before_bytes} after={after_bytes} trimmed={trimmed} budget={state_budget}")
        if callable(cfg.log):
            cfg.log(log_line)
        else:
            LOGGER.warning(log_line)
    return "\n\n".join(part for part in (foldable_text, trim_notice, *protected) if part)


LIBRARY_ADDED = 5  # Lines of a resumed session's 资料库新增, its count line among them.


def library_added(state_dir, project_id, since) -> str:
    """What a resumed session is told of the library (its index came whole in the new session's pack, ``library_index``):
    the entries added since ``since`` (the lead's previous turn began), newest first, in at most LIBRARY_ADDED lines; '' for
    none, and without COVEY_PROJECT_MEMORY=1 (W2-C)."""
    if not projects.memory_enabled():
        return ""
    rows = [row for row in reversed(project_library.entries(state_dir, project_id))
            if float(row.get("at") or 0) > float(since)]
    if not rows:
        return ""
    shown = rows if len(rows) <= LIBRARY_ADDED else rows[:LIBRARY_ADDED - 1]
    labels = {topic: topic_label(Path(state_dir), topic) or topic[:8] for topic in {row["topic_id"] for row in shown} if topic}
    lines = [f"- {project_library.line_of(state_dir, project_id, row, labels.get(row['topic_id'], ''))}" for row in shown]
    if len(rows) > len(shown):
        lines.append(f"- 另有 {len(rows) - len(shown)} 条（新会话的专项状态里列全）")
    return f"资料库新增 {len(rows)} 条（上一轮开始以来）：\n" + "\n".join(lines)


STOPPED_SHOWN = INBOX_ROWS  # What a stopped turn was given whole (``chosen`` of what it took); a backlog it took folded is counted.


def stopped_block(state_dir, record, key) -> str:
    """When the lead's turn before ``key`` was stopped by the owner (core/jobs.py owner_stopped) with receipts it had taken:
    how many, and the first of them, for the next turn (W2-C: they are not given back, so no wake-up comes for them again,
    ``gives_back``); '' otherwise."""
    last = previous_turn(state_dir, str(record.get("lead_topic_id") or ""), key) if key else None
    if last is None or not owner_stopped(last):
        return ""
    taken = taken_receipts(state_dir, record["id"], str(last.get("key") or job_key(last.get("message_id"), last.get("job_id"))))
    if not taken:
        return ""
    whole = chosen(taken, STOPPED_SHOWN)
    lines = [receipt_line(item) for item in whole]
    if whole.left:
        lines.append(f"- 另有 {whole.left} 条是积压时按话题合并给它的，不再逐条列")
    return (f"上一轮被用户停了，它拿到的 {len(taken)} 条回执没读完（不会再为它们叫醒你）：\n"
            + "\n".join(lines))


# The session.

def previous_turn(state_dir, topic_id, key, records=None):
    """The lead topic's last turn before ``key`` that started (its job record), or None. ``records``: the topic's job records
    when the caller has read them (app/web/web_session.py), else read here, from jobs/ and then the archive (core/jobs.py
    topic_turns): a lead quiet a month has its last turn in jobs/archive/ only, and a turn after that must still see how long
    it was idle and on which model it ran."""
    def started(record):
        return (record.get("key") != key and record.get("status") not in {"waiting_workspace"}
                and (record.get("status") in ENDED or record.get("status") in {"waiting_user"} or record.get("session_id")))
    if records is None:
        return next(filter(started, topic_turns(state_dir, topic_id)), None)
    return max(filter(started, records), key=lambda record: int(record.get("job_id") or 0), default=None)


REBUILD_CODES = ("", "tokens", "idle", "model", "binding", "prev_failed")  # A lead turn's ``session_rebuild_reason`` (``tokens`` kept for historical records).


def rebuild(state_dir, topic_id, key, model, now=None, session_id="", records=None) -> tuple[str, str]:
    """(code, words) of why the lead's session must be built again (('', '') when it may go on; ``code`` one of
    ``REBUILD_CODES``): the topic was idle over RESET_IDLE or the model is not the previous turn's. Context compaction
    is handled natively by each Harness CLI, aligned with ordinary topics. ``records``: the topic's job records when
    the caller has them (app/web/web_session.py), else read here."""
    last = previous_turn(state_dir, topic_id, key, records)
    if last is None:
        return "", ""
    ended = board_read.ended_at(last)
    if ended and now_of(now) - ended > RESET_IDLE:
        return "idle", "空闲超过 24 小时"
    before = str(last.get("model") or "")
    if before and model and before != model:
        return "model", f"换了模型（{before} → {model}）"
    return "", ""


def missing_reason(state_dir, topic_id, key, binding) -> str:
    """Why a lead's turn has no session to go on (the code a new session's turn records): ``prev_failed`` when the
    previous turn did not end well (its session was not kept), ``binding`` when it ran on another Harness or binding
    revision (a 🔁 换配置 cleared the pointer); '' for a first turn, or none of these."""
    last = previous_turn(state_dir, topic_id, key)
    if last is None:
        return ""
    if last.get("status") not in GOOD_ENDS:
        return "prev_failed"
    harness, revision = binding
    if (harness and last.get("harness_id") and last.get("harness_id") != harness) or (
            revision and last.get("binding_revision") and str(last.get("binding_revision")) != str(revision)):
        return "binding"
    return ""


def settle_session(ctx, job, sessions, runtime, revision, session_id, now=None):
    """(revision, session_id) a lead's turn starts with (app/turns/worker.py ``_start_turn``): the pointer cleared when
    ``rebuild`` says so, so the turn starts a new session and the pack goes in whole. Every lead turn records why its
    session is new (``session_rebuild_reason``, one of ``REBUILD_CODES``, '' when it goes on or is the first) on its job
    record: the reason was only in its runner's log. Other topics, and a lead topic with the switch off, are not touched."""
    if not butler.is_lead(job.topic_id, job.chat_id):
        return revision, session_id
    key = job_key(job.message_id, job.job_id)
    if not session_id:
        try:
            topic = read_object(topic_file(ctx.state_dir, job.topic_id))
            code = missing_reason(ctx.state_dir, job.topic_id, key, (topic.get("harness_id"), topic.get("binding_revision")))
        except (OSError, ValueError):
            code = ""
        _note_rebuild(ctx, job, code, runtime)
        return revision, session_id
    code, reason = rebuild(ctx.state_dir, job.topic_id, key, job.model or ctx.model, now, session_id)
    _note_rebuild(ctx, job, code, runtime)
    if not code:
        return revision, session_id
    with runtime.session_lock:
        cleared = sessions.clear_session(ctx, revision, session_id)
    runtime.log(f"lead session rebuilt job=#{job.job_id} topic={job.topic_id[:12]}: {reason}")
    return sessions.capture_session(ctx) if cleared else (revision, session_id)


def _note_rebuild(ctx, job, code, runtime) -> None:
    """The lead turn's ``session_rebuild_reason`` on its job record; a failure is a line in the log."""
    try:
        upsert_job_record(ctx.state_dir, job.message_id, session_rebuild_reason=code)
    except (OSError, ValueError) as exc:
        runtime.log(f"lead rebuild reason not recorded job=#{job.job_id}: {type(exc).__name__}")


# The turn.

def held(ctx):
    """``ctx`` held to LEAD (core/harness.py TOOL_LIMIT: reading, searching and the Bridge's tools, on whichever Harness the
    lead runs); a stricter limit the turn has already (``HELD_BY``) stays."""
    if ctx.options.get(TOOL_LIMIT) in HELD_BY:
        return ctx
    return dataclasses.replace(ctx, options={**ctx.options, TOOL_LIMIT: LEAD})


def lead_turn(ctx, job, prompt, session_id, log, release, now=None):
    """(context, message) of a lead's turn: the Bridge's tools of the lead, the turn held to reading (``held``), and the
    message headed by the rules and the state pack. A turn whose project record is gone (``read_record``) goes on as the
    butler's would not: no tools, the message as it is, held to reading all the same."""
    found = projects.topic_project(ctx.state_dir, job.topic_id)
    record = projects.read_record(ctx.state_dir, found.id) if found is not None else {}
    if not record:
        log(f"lead turn without a project record job=#{job.job_id}")
        return held(ctx), prompt
    key = job_key(job.message_id, job.job_id)
    config = butler.mcp_config(release, ctx.state_dir, key, sys.executable, lead=record["id"])
    ctx = held(dataclasses.replace(ctx, options={**ctx.options, "mcp_config": config}))
    if job.kind != "chat":
        return ctx, prompt
    # The rules at the system level (app/memory/rules_sent.py, app/turns/runs.py bridge_rules) or here; the pack whole in a new session
    # and when the turn's plan says the conversation may have lost the packs before, else three of its parts by what
    # changed since the session read them (``pack_sent``).
    from covey.app.memory import rules_sent

    plan = getattr(job, "rules_plan", None)
    at_system = rules_sent.at_system(job)
    whole = not session_id or rules_sent.lost(job)
    rules = "" if at_system else lead_rules(record.get("style"), noted=_noted(ctx), state_dir=ctx.state_dir)
    kind = turn_source.kind(job)
    note = ANSWER_NOTE if kind == turn_source.ANSWER else OWNER_NOTE if kind in OWNER_PRESENT else ""
    reserved = (len(rules.encode("utf-8")) + len(note.encode("utf-8"))
                + len(str(prompt or "").encode("utf-8")) + TURN_TAIL_RESERVE_BYTES)
    max_pack_bytes = max(MIN_STATE_BUDGET_BYTES, PROMPT_SAFE_BYTES - reserved)
    keep = {}
    job.pack_pending = None  # This turn's alone (``pack_settle``): never one an earlier try of the job left.
    try:
        pack = state_pack(ctx.state_dir, record, key, full=whole,
                          since=board_read.previous_start(ctx.state_dir, job.topic_id, job.job_id) if session_id and not whole else None,
                          sent=pack_sent(ctx.state_dir, record["id"], job, session_id) if at_system and not whole else None,
                          keep=keep, words=turn_words(ctx, job),
                          budget=PackBudget(max_pack_bytes=max_pack_bytes, log=log))
        if plan is not None:
            job.pack_pending = {"project": record["id"], **keep}
    except Exception as exc:  # noqa: BLE001 - the turn goes on with the rules alone
        log(f"lead state pack unavailable job=#{job.job_id}: {type(exc).__name__}")
        pack = "[专项状态暂时读不到：先用 topic_read 看话题]"
    return ctx, "\n\n".join(part for part in (rules, pack, note, prompt) if part)


def turn_words(ctx, job) -> str:
    """The owner's own words of the lead's turn ``job`` (app/memory/memory_turn.py owner_words), what the pack's 资料 are looked up by
    besides the questions handed to the lead; '' for a turn whose words are not his (a wake-up's)."""
    from covey.app.memory.memory_turn import owner_words

    try:
        if not turn_source.behavior(job).owner_words:
            return ""
        return owner_words({"user_text": getattr(job, "user_text", ""), "message_id": getattr(job, "message_id", "")},
                           ctx.state_dir)
    except Exception:  # noqa: BLE001 - the 资料 are then looked up by the questions alone
        return ""


def _noted(ctx) -> bool:
    """Whether the Bridge notes the owner's own words of a lead's topic (app/memory/memory_turn.py learner_reads)."""
    from covey.app.memory.memory_turn import learner_reads

    return learner_reads(ctx)


def rules_of(ctx, job) -> str:
    """The lead's rules for ``job``'s turn (``lead_rules`` with its project's style), '' without a project record."""
    try:
        found = projects.topic_project(ctx.state_dir, job.topic_id)
        record = projects.read_record(ctx.state_dir, found.id) if found is not None else {}
    except (OSError, ValueError):
        return ""
    return lead_rules(record.get("style"), noted=_noted(ctx), state_dir=ctx.state_dir) if record else ""


def pack_sent(state_dir, project_id, job, session_id) -> dict | None:
    """What the lead's session ``session_id`` read of the pack (``<state>/projects/<id>/pack-sent.json``, written after
    its turns that ended well: ``pack_settle``), None for another session or none."""
    saved = read_object(projects.folder(state_dir) / project_id / PACK_SENT)
    harness = str(getattr(job, "result_backend", "") or "")
    return saved if session_id and saved.get("session") == f"{harness}:{session_id}" else None


def pack_settle(ctx, job, log=None) -> None:
    """After a lead's turn that ended well (app/memory/rules_sent.py ``settle``): what its pack said of the three parts becomes
    what its session has read (``pack_sent``). Never raises."""
    pending = getattr(job, "pack_pending", None)
    session_id = getattr(job, "session_id", None)
    if not isinstance(pending, dict) or not pending.get("project") or not session_id:
        return
    try:
        target = projects.folder(ctx.state_dir) / pending["project"] / PACK_SENT
        value = {"v": 1, "session": f"{getattr(job, 'result_backend', '') or ''}:{session_id}",
                 "job": job_key(job.message_id, job.job_id),
                 **{name: pending.get(name) for name in ("topics", "memory", "decisions")}}
        with resource_lock("record", target.absolute()):
            write_json(target, value, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - the next turn then reads the parts whole
        if log is not None:
            log(f"lead pack sent not recorded job=#{getattr(job, 'job_id', '')}: {type(exc).__name__}")


# What the turn did.

def outcome_line(state_dir, key) -> str:
    """The lead's turn ``key`` in a line when it opened or handed on to no thread (app/butler/butler_reply.py outcome_words says
    those): the note it recorded or the project it finished; '' with neither."""
    job = read_job_record(job_file(state_dir, key)) or {}
    found = projects.topic_project(state_dir, str(job.get("topic_id") or ""))
    record = projects.read_record(state_dir, found.id) if found is not None else {}
    if record.get("state") == projects.DONE and record.get("state_job") == key:
        return "专项完成：" + cut(str(record.get("state_reason") or ""), 30)
    notes = [row for row in record.get("notes") or () if isinstance(row, dict) and row.get("job") == key]
    return "记进展：" + cut(str(notes[-1].get("text") or ""), 30) if notes else ""


# What a 协作 consult of the lead reads (app/collab/collab_channel.py): the pack, nothing taken.

def peek_receipts(state_dir, project_id, limit=INBOX_ROWS) -> Taken:
    """The receipts no turn of the lead has read for good, the ``limit`` a turn would be given (``chosen``), oldest first, and
    how many more; read only: none is marked as taken (the lead's own turn takes them, ``take_receipts``), and none folded
    (a fold counts as read, ``backlog_lines``)."""
    return chosen([item for _, item in _waiting(state_dir, project_id, "")], limit)


def read_only_pack(state_dir, record) -> str:
    """The lead's state pack (``state_pack``, whole) as a 协作 consult of the lead reads it: its receipts peeked
    (``peek_receipts``), never taken, so the lead's next turn reads them all the same."""
    return state_pack(state_dir, record, "", full=True, receipts=peek_receipts(state_dir, record["id"]))
