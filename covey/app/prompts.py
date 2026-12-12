"""Shared prompt builders: the bridge rules and each turn's message.

The rules are the same on every turn of a topic: who the model is and the bridge's
constraints, the workspace, and the checkpoint contract. A backend whose capabilities
declare ``system_instructions`` sends them at system level on every turn; for any other
backend they open the message of a fresh session (``app/turns/runs.py``). The message says what
changes per turn: the time, the user's message (with the earlier conversation on a fresh
session), and this turn's checkpoint file. Templates are joined line by line, so a
multi-line message never shifts their indentation.
"""

from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path
from typing import Any

from covey.cards.review import render_history
from covey.core.by_line import SENDER_HEAD
from covey.core.process_env import env_flag
from covey.core import extensions, knowledge, notes, projects, schedules, topic_first, turn_source
from covey.core import figure as core_figure
from covey.core import memory as core_memory
from covey.core.text import short_count, stamp
from covey.core.checkpoint import ASK_SHORT, checkpoint_rules
from covey.core.butler_tool_specs import BUTLER_RULES_ENV, DISPATCH_BUTLER, DISPATCH_OWN

# The one rule about language (5.9 row 13: said once in a turn's rules, which are all in Chinese). Commands' and subtasks'
# descriptions show on the task card's 执行过程 (core/text.py step_action): the owner reads them, so they are in his
# language too. Antigravity's calls say it in toolSummary (backends/agy/bridge.py tool_summary); a command with no such
# field (Codex's) says it in a comment it begins with (core/text.py command_purpose): 2026-11-24 T738, their steps read
# "set -euo pipefail for v in http_proxy…" one under another.
LANGUAGE_RULE = ("写给人看的话都用用户提问的语言，用户用中文就写中文：最终回复、进度说明、总结，以及工具调用里写给人看的说明"
                 "（命令和子任务的 description、待办条目，它们会显示在飞书任务卡的“执行过程”里；工具调用的 toolSummary 也一样；"
                 "命令没有这类说明字段时，命令第一行写一行注释 `# 这一步做什么`）。")

# Scoped searches and stopping commands: universal defaults for shared hosts and containers. An enabled extension may
# still override them via SETTINGS ``search_rules`` and ``search_reminder`` (core/extensions.py).
# The home's AGENTS.md says where to search and how to stop a command (core/home.py RULE_LINES search, stop): these keep
# what it does not, for a topic's and a 代答 turn's shell; the butler and a lead get none (no shell of theirs runs a search).
DEFAULT_SEARCH_RULES = (
    "- 搜索设真正的超时（如 `timeout --kill-after=2s 30s`），不整树扫工作区根、家目录或数据目录。",
    "- 搜索报 134/137 时缩小范围，不原样重跑也不调大内存上限；停命令按进程组停（`kill -TERM -- -<PGID>`）。",
)
SEARCH_RULE = "搜索限定在具体目录并设真正的超时；停命令要停整个进程组，不留下还在跑的进程。"
SEARCH_RULES_SETTING, SEARCH_REMINDER_SETTING = "search_rules", "search_reminder"


def search_rules() -> tuple[str, ...]:
    """The constraints' lines about searches and stopping commands, each a "- " bullet: an enabled extension's
    ``search_rules`` (its lines as written), else DEFAULT_SEARCH_RULES."""
    text = extensions.setting(SEARCH_RULES_SETTING, "").strip()
    if not text:
        return DEFAULT_SEARCH_RULES
    return tuple(line if line.startswith(("- ", "  ")) else "- " + line for line in text.splitlines() if line.strip())


# 富文本块 (core/rich_md.py, docs/ui.md 富文本块): what the cards and the web page draw beyond Markdown, in the first
# message's rules only (a resumed turn's reminder does not repeat it). Named for long deliveries and comparisons alone
# (T1261): listed as a menu, they were reached for in replies of any length.
RICH_RULE = ("- 收起明细用 `<details><summary>标题</summary>...</details>`；提示框（`> [!NOTE]`/`[!WARNING]`，最多两个）、"
             "`- [ ]` 清单和 `metrics` 指标条（只放实测数）只在长交付或方案对比时用，块里不再套块。")
# 图解 (core/figure.py): beside RICH_RULE in a topic's first message; regular flows, charts and comparison tables use
# structured JSON (rendered natively on the web workbench), while custom mechanisms or simulations use HTML fragments.
FIGURE_RULE = (
    "- 讲流程、画数据图、做排查对比，或者讲复杂机制看图比读字快时，可以配一张图解：先跑 `covey figure guide` 照着写、出图、看一眼图再放进回答；"
    "常规流程、图表和排查对比优先写结构化 JSON（网页原生宽屏渲染，飞书自动出静态图），只有特殊机制或自定义仿真才写 HTML 片段；"
    "一条回答最多一张，图里的数字要算出来或实测过，结论照样写在正文。"
)


# How a reply reads, in the owner's four principles (one place for every role: conclusion first, laid out for a phone, the
# details kept out of the body, colleagues' everyday words). The figures a reply oversteps (how long a bullet is, how many
# columns a table has) are core/reply_check.py's to count, not words for the rules to repeat. Like STYLE_RULE it lists no
# banned words: a model says back what its rules say. ``writing_rules`` gives the read-only roles (the butler, a lead) theirs:
# they keep no local report and write nothing into a repository.
WRITING_HEAD = ("- 第一句写结论或要用户定的事，单独一行；一两句能答完就直接答完。复杂排查先替没读过背景的人问一遍：跟谁比、"
                "真正原因是什么，答清了再下结论。")
WRITING_LAYOUT = ("- 按手机上读来排：多点信息用短列表，每条只讲一个重点；有先后的用编号，分几块时用 `###` 小标题；"
                  "挑最关键的一两句判断加粗，不给每条套加粗标签。")
WRITING_DETAIL = ("- 正文只留影响判断的结论、依据和取舍；完整证据、宽表、逐项清单和长日志{where}。对比表写清跟谁比、单位统一；"
                  "提交号写 7 到 8 位短号，文件写短名或仓库内相对路径，不贴本机绝对路径。")
WRITING_WORDS = ("- 用同事之间的日常说法写{what}：通用英文词保留英文（如 sidecar），不逐词硬译，也不自造简称，"
                 "旧文档和脚本里的简称也翻回平常话；首次提到题号或术语带半句白话解释，不补客套话和免责声明。")
DETAIL_WHERE = {"topic": "写进本地报告（登记进检查点 artifacts）或收进 `<details>`", "coordinator": "收进 `<details>` 或留在话题里"}
WORDS_WHAT = {"topic": "（回复、提交说明、MR/PR、代码注释和文档都一样）", "coordinator": ""}


def writing_rules(topic: bool = True) -> tuple[str, ...]:
    """The four writing principles as a topic's turn (``topic``) or the butler's and a lead's have them."""
    role = "topic" if topic else "coordinator"
    return (WRITING_HEAD, WRITING_LAYOUT, WRITING_DETAIL.format(where=DETAIL_WHERE[role]),
            WRITING_WORDS.format(what=WORDS_WHAT[role]))


WRITING_RULES = writing_rules()


# How the Chinese of what people read is written (docs/ui.md 第 7 节): the replies of a topic, the
# butler and a lead go onto cards and the web page as they are, the most words of the whole interface, so the typography
# Covey's own words keep goes to the models too, in one line of at most STYLE_CHARS characters. Like WRITING_RULES it lists
# no banned words. 代答's replies are the owner's own words to other people (proxy_constraints), and keep their own style.
STYLE_CHARS = 60
STYLE_RULE = "写给人看的中文：中英文、中文和数字之间留空格，用全角标点和“”，不用感叹号；用第一人称直说。"
assert len(STYLE_RULE) <= STYLE_CHARS


# For a backend without a system channel the rules are only in a fresh session's message;
# these lines restate the reply contract on each resumed turn (``resume_reminders``), tailored by role.
RESUME_HEAD = (
    "接着这个话题做，要追问就在这里问；报告留在本地，用户要发时再发。",
    "只回复要发回飞书的正文：第一句写结论单独一行；多点信息用短列表，每条一个重点，关键判断加粗；"
    "完整证据、宽表和清单放本地报告或收进 `<details>`；提交号写 7 到 8 位短号、文件写短名。",
    "回复和写进仓库的提交、MR、注释、文档都用同事之间的日常说法：通用英文词保留英文，不逐词硬译，也不自造简称。",
    "要确认之前，先把方案和决策背景写全，不缩成一句提问；对比表写清跟谁比，首次提题号或术语带半句解释。",
)
RESUME_HEAD_BUTLER = (
    "只回复要发回飞书的正文：第一句写结论单独一行；多点信息用短列表，关键判断加粗；"
    "用同事之间的日常说法，通用英文词保留英文，不逐词硬译，也不自造简称。",
)
RESUME_HEAD_LEAD = (
    "用户在场的轮回复直发给他：第一句写结论单独一行，多点信息用短列表，关键判断加粗，长明细收进 `<details>`；"
    "叫醒轮回复不发给用户，只写几行调度记录，要定用 project_ask，要报用 project_note 标 report；"
    "用同事之间的日常说法，不逐词硬译，也不自造简称。",
)
RESUME_HEAD_EXTERNAL_AGENT = (
    "接着处理这个外部会话触发的 /agent 任务：任务彻底完成后的最终回复会直接发回外部会话给对方看。",
    "最终回复只写给外部对方看的正式内容，不写内部过程、本机路径、`<details>` 折叠块或工作汇报；严禁自行调用外发工具直接发消息。",
    "需要用户本人确认或遇高危操作时，照常在检查点写 requires_user=true 和 questions，平台会私密发提问卡给用户确认，不会发到外部会话。",
)
RESUME_REMINDERS = "\n".join((*RESUME_HEAD, STYLE_RULE, SEARCH_RULE, LANGUAGE_RULE))


# A topic's resumed turn whose previous turn left the model's context high (``context_high``): one line with the
# figures that asks for the checkpoint first, so a compaction in the turn loses no progress, and says the turn goes on
# as usual. The CLIs compact on their own near the end of the window (Claude Code at about 97 万 of 100 万, Codex at 90 %
# of its model's window), so the line comes from HIGH_SHARE of the window, or only ROOM short of it on a large one: a
# turn grows the context by less than ROOM nearly always (Claude 1M p99 32 万), and a 1M session is not told from 60 万
# on. "上下文快满了" made T774 stop short of its work and say its context was full while the session went on; a list of
# the wrong moves (停下、提前收尾、留给下一轮) named the very moves it was to keep from, so the line only says what to do.
HIGH_SHARE = 0.6
ROOM = 300_000
CONTEXT_HIGH = ("上一轮结束时上下文 {used} / {window} token，系统会自动压缩，会话照常接着用。"
                "先把检查点的 completed 和 next_step 更新到最新（压缩后靠它接上进度），接着完成当前任务。")


def context_high(record: dict | None) -> str:
    """CONTEXT_HIGH with its figures when ``record`` (the previous turn's) holds a context size of at least HIGH_SHARE
    of the window the backend reported for that model and at least the window less ROOM; '' for anything else, a
    window not known included."""
    tokens, window = (record or {}).get("context_tokens"), (record or {}).get("context_window")
    if type(tokens) is int and type(window) is int and window > 0 and tokens >= max(HIGH_SHARE * window, window - ROOM):
        return CONTEXT_HIGH.format(used=short_count(tokens), window=short_count(window))
    return ""


def resume_reminders(
    notes: tuple[str, ...] = (),
    lead: bool = False,
    butler: bool = False,
    external_agent: bool = False,
) -> str:
    """Role-tailored resumed-turn reminders with ``STYLE_RULE``, a topic's SEARCH_RULE (an enabled extension's
    ``search_reminder`` in its place; the butler and a lead run no searches of their own), ``LANGUAGE_RULE``, then the
    backend's own constraints (``notes``: its ``prompt_notes`` this turn)."""
    if external_agent:
        head = RESUME_HEAD_EXTERNAL_AGENT
    elif lead:
        head = RESUME_HEAD_LEAD
    elif butler:
        head = RESUME_HEAD_BUTLER
    else:
        head = RESUME_HEAD
    search = () if lead or butler else (extensions.setting(SEARCH_REMINDER_SETTING, "").strip() or SEARCH_RULE,)
    return "\n".join((*head, STYLE_RULE, *search, LANGUAGE_RULE, *notes))


def _now() -> str:
    return _dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")

SHORT_WAIT_MINUTES = 5  # Where a short wait (polled with short commands) ends and a long one (a revisit, or the lead's next turn) begins.
LOCAL_FOREGROUND_MINUTES = 10  # A local test or build expected to end within this runs in the foreground, whatever else the turn has.


# What a turn waiting longer than SHORT_WAIT_MINUTES does (``long_wait``), by its topic (app/turns/runs.py waits_of).
WAIT_REVISIT, WAIT_BG_REVISIT, WAIT_BG, WAIT_LEAD = "revisit", "bg_revisit", "bg", "lead"


def long_wait(waits: str = "") -> str:
    """What a turn does of a long wait and a long command, one answer for each: what it can use (``waits``: ``bg_revisit``
    local 长命令 and 到点回来看, ``revisit`` 到点回来看 only, ``bg`` local 长命令 only, ``lead`` the project lead's next turn,
    or none), then what kind of thing it waits for, then how long. A wait for something outside past SHORT_WAIT_MINUTES
    goes to a revisit, the lead or the owner; a local test or build within LOCAL_FOREGROUND_MINUTES runs in the foreground;
    any other long local command goes to 长命令 where the turn has it. A turn without 长命令 is never told of it."""
    later = ("照下面的“到点回来看”约好回看再结束这一轮" if waits in (WAIT_REVISIT, WAIT_BG_REVISIT) else
             "结束这一轮，交给负责人下一轮再看" if waits == WAIT_LEAD else
             "先告诉用户现状和预计什么时候有结果，再结束这一轮")
    local = f"本机测试和构建预计 {LOCAL_FOREGROUND_MINUTES} 分钟内跑完的，前台一次跑完，不放后台轮询"
    if waits in (WAIT_BG, WAIT_BG_REVISIT):
        local += "；其他本机长命令照下面的“本机长命令”用 covey bg 启动"
    return f"预计 {SHORT_WAIT_MINUTES} 分钟内出结果的才这样轮询，更久的{later}。{local}。"


WORK_RULE = "- 权限允许时，用户要你做的，你可以在当前工作区里看文件、改代码、跑验证命令。"


# What the owner reads is words (T969): a short code, a checklist's or an action's number, a message's or a question's id and
# the design's own words for the memory stay in the tools' arguments and the checkpoint; core/memory_words.py rewrites what a
# long session still lets through, at the outlets.
CODES_RULE = ("- 记忆短码、检查表条目编号和内部消息/问题 id 只写在工具参数和检查点里；"
              "写给用户的话直接说那条规矩或决定是什么（如“按你说的改完就部署”），不带短码和内部编号。")


def external_agent_note(chat_title: str = "", chat_type: str = "p2p", impersonates_owner: bool = True) -> str:
    """Who reads what of an external shared-chat ``/agent`` turn, in one place: who gets the final reply and how it is
    sent, where a question goes, and that what the checkpoint contract says of "the reply" and local reports is the
    owner's, not the other side's (the contract is the ordinary topic's, app/turns/runs.py ``_rules_text``)."""
    kind = "外部群聊" if str(chat_type or "").lower() == "group" else "外部私聊"
    title = str(chat_title or "").strip()
    where = f"{kind}「{title}」" if title else kind
    as_whom = "以用户本人的名义" if impersonates_owner else ""
    return "\n".join((
        f"- 这一轮谁看什么（以这一段为准）：本任务由用户在{where}通过 /agent 触发。最终回复给外部会话的对方看，任务彻底完成后由桥接器"
        f"{as_whom}统一发回；你不要自己调 lark-cli 或别的工具往外部聊天发消息。",
        "- 最终回复只写给对方看的正式答复，自然简洁；不写内部排查过程、本地文件路径和报告、记忆短码、任务状态、`<details>` 折叠块，"
        "也不写“已查清、拟回复如下”这类对用户本人汇报的话。执行约定里“飞书回复”“完整证据放本地文件”说的是给用户本人的回复：证据照样留在本地，"
        "最终回复里不提。",
        f"- 要用户本人确认、补充信息或涉及{ASK_SHORT}时，照常在检查点写 requires_user=true 与 questions：问题卡和这一轮的说明只私发给用户本人，"
        "不进外部会话，决策背景写在问题卡里给他看；他确认后再写发回外部会话的最终回复。",
    ))


# A topic of a group open to its members (app/access.py active; app/turns/runs.py adds them to the constraints' notes):
# who speaks, whose the machine is, whom a reply is to.
GROUP_RULES = (
    "群聊话题里谁说的看每条消息开头的“发送者”：“用户本人”是用户，“群成员”是群里的同事。本机的环境、配置和数据都是用户本人的；"
    "群成员说“我的环境”“我的配置”指他自己那边，别把本机数据当成他的，先问清或按代码共性排查。",
    "几个人接力同一个话题时，回复开头自然点名在回谁（如“张三，……”）；要用户本人拍板的事，问题里写清是谁提的。",
)


def constraints(backend_name: str, runtime_note: str = "", notes: tuple[str, ...] = (), waits: str = "", *,
                lead: bool = False, butler: bool = False,
                external_agent: bool = False, external_note: str = "") -> str:
    """The bridge's constraints of a turn, tailored to the turn's role: ``lead`` (read-only project lead) and
    ``butler`` (quick-answer and dispatch front desk) drop what only a topic does (a local report and its artifacts,
    commits and comments, rich blocks, searches and stopping commands, polling loops, asking again in its thread) so they
    carry no rule that never applies to them and none that contradicts theirs (a lead asks with project_ask)."""
    runtime_note = runtime_note or f"{backend_name} 的权限由这个桥接器控制"
    topic = not lead and not butler
    wait_line = (
        "- 你干活时用户发来的话，只在两次工具调用之间才送到你这里。等用户（扫码、确认）或外面的事（部署、任务、网页）时，"
        f"用每次最多 30 秒的短命令轮询，不要长时间阻塞。{long_wait(waits)}"
    )
    if external_agent:
        ext_block = external_note.strip() or external_agent_note()
        return "\n".join((
            f"你是 {backend_name}，正在处理用户从外部聊天触发的 /agent 任务。",
            "",
            "这个桥接器的约束：",
            ext_block,
            "- 结论和数字只写查到的、跑出来的，推算的标明是推算；提交成功、排队中、进程还在、HTTP 200 都不算做完。",
            "- " + STYLE_RULE,
            f"- 你在桥接器里运行，{runtime_note}。",
            WORK_RULE,
            "- 不做破坏性操作、不碰密钥、不大范围改文件系统、不启动长期运行的服务，除非用户最新一条消息明确要求且风险低。",
            *search_rules(),
            wait_line,
            *((CODES_RULE,) if core_memory.enabled() else ()),
            "- " + LANGUAGE_RULE,
            *("- " + note for note in notes),
        ))
    return "\n".join((
        f"你是 {backend_name}，通过飞书回复用户。",
        "",
        "这个桥接器的约束：",
        "- 只回复要发回飞书的消息正文。",
        "- 结论和数字只写查到的、跑出来的，推算的标明是推算；提交成功、排队中、进程还在、HTTP 200 都不算做完。",
        *writing_rules(topic),
        *((RICH_RULE,) if topic else ()),
        *((FIGURE_RULE,) if topic and core_figure.enabled() else ()),
        "- " + STYLE_RULE,
        f"- 你在飞书桥接器里运行，{runtime_note}。",
        *((WORK_RULE,) if topic else ()),
        *(() if lead else ("- 不做破坏性操作、不碰密钥、不大范围改文件系统、不从飞书启动长期运行的服务，除非用户最新一条消息明确要求且风险低。",)),
        *(search_rules() if topic else ()),
        *((wait_line,) if topic else ()),
        *(("- 这个飞书话题是一个持续的会话：要追问就在这里问，在这里接着做。",
           "- 报告和 diff 留在本地，用户要求发布时才发；除非直接有用，不写内部推理和工具日志。") if topic else ()),
        *((CODES_RULE,) if core_memory.enabled() else ()),  # COVEY_MEMORY=0: the rules as they were.
        "- " + LANGUAGE_RULE,
        # A backend's own constraints, one bullet each, after the shared ones.
        *("- " + note for note in notes),
    ))


def proxy_constraints(backend_name: str, runtime_note: str = "", notes: tuple[str, ...] = ()) -> str:
    """The rules of a 代答 topic's turns, in place of ``constraints`` and the checkpoint contract: its replies
    go to other people as the owner, in plain text; the Markdown layout, the checkpoint, its questions and 话题要点
    of an ordinary topic only drew its turns into bookkeeping (two of a turn's three tool calls wrote the checkpoint)."""
    runtime_note = runtime_note or f"{backend_name} 的权限由这个桥接器控制"
    return "\n".join((
        f"你是 {backend_name}，通过飞书桥接器替用户回复别人（代答）。",
        "",
        "这个桥接器的约束：",
        "- 这是代答话题：每一轮替用户回复一个联系人，最终回复会原样以用户本人的身份发给对方；怎么回写在每批消息里。",
        f"- 你在飞书桥接器里运行，{runtime_note}。",
        "- 只做读取和查询（聊天、文档、代码、记录）；不改代码和配置、不部署、不删东西（联系人笔记照每批的说明更新）；"
        "不要自己用 lark-cli 或别的工具发飞书消息，回复由 Bridge 发出。",
        "- 不用写检查点，也不写话题要点。",
        *search_rules(),
        "- " + LANGUAGE_RULE,
        *("- " + note for note in notes),
    ))


def workspace_block(workspace_name: str, workdir: Path, device: str = "", remote_workdir: str = "") -> str:
    # On a device the directory is the device's, written as text: the hub's stand-in is never shown (it is no directory).
    place = (f"当前工作目录：{remote_workdir}（在设备 {device} 上，这个任务的文件都在那台机器上）\n"
             if device else f"当前工作目录：{Path(workdir).resolve()}\n")
    return (
        f"当前工作区：{workspace_name or 'default'}\n"
        + place +
        "先读并遵守这个工作区里适用的 AGENTS.md / CLAUDE.md 和存储约定。"
        "项目产出放在这个工作区规定的位置；只在允许时用它的 .local/，有配置的外部或 NAS 数据目录就用它。"
        "桥接器的源码仓库、服务状态目录和隔离的 HOME 都不决定项目产出的根目录。"
        "明确给出的检查点路径只用来写检查点，不要据此推断产物目录。"
    )


# The owner's principles (core/principles.py), after the workspace in the rules and in each resumed turn's reminder.
PRINCIPLES_CHARS = 2000  # Of the principles' lines; the oldest go first past it.
# What a principle already allows is not asked again. Said in the principles' head and, with COVEY_MEMORY=1, in the memory's
# rules.
ASK_AFTER_PRINCIPLES = "要问用户之前，先看这些原则：原则里已经同意的事（比如测试通过就合并、空闲时直接部署）照着做，不要再问。"
PRINCIPLES_HEAD = ("用户的原则（用户说过、长期适用的原则和偏好；做事时照着做，不用再问用户“之前的思路”是什么。"
                   "和用户这一轮的话冲突时，以这一轮为准。" + ASK_AFTER_PRINCIPLES + "）：")


def principles_block(owner, workspace=(), workspace_name: str = "", limit: int = PRINCIPLES_CHARS) -> str:
    """The owner's principles a turn reads: 通用 (``owner``), then those of ``workspace_name`` (``workspace``), each
    oldest first; '' when there are none. Past ``limit`` characters of lines the oldest are left out, either group,
    and a last line says how many; one marked 常驻 (``pinned``, core/principles.py pin) never is."""
    rows = [(str(item.get("at") or ""), 0, i, "- " + item["text"], item.get("pinned") is True) for i, item in enumerate(owner)]
    rows += [(str(item.get("at") or ""), 1, i, "- " + item["text"], item.get("pinned") is True) for i, item in enumerate(workspace)]
    if not rows:
        return ""
    kept, used = [row for row in rows if row[4]], sum(len(row[3]) + 1 for row in rows if row[4])
    for row in sorted((row for row in rows if not row[4]), key=lambda row: (row[0], row[1], row[2]), reverse=True):
        if used + len(row[3]) + 1 > limit:
            break
        kept.append(row)
        used += len(row[3]) + 1
    lines = [PRINCIPLES_HEAD]
    for group, title in ((0, "通用："), (1, f"工作区 {workspace_name}：")):
        shown = sorted((row for row in kept if row[1] == group), key=lambda row: (row[0], row[2]))
        if shown:
            lines += [title, *(row[3] for row in shown)]
    if len(kept) < len(rows):
        lines.append(f"另有 {len(rows) - len(kept)} 条较早的原则未列出。")
    return "\n".join(lines)


# 专项记忆 and 资料库 (core/project_memory.py, core/project_library.py), when COVEY_PROJECT_MEMORY=1: what a topic of a project reads, after
# the principles in the rules and in each resumed turn's reminder (app/project/project_context.py builds the lines).
PROJECT_CHARS = 3000  # Of the memory's lines given as they are; the oldest go first past it. The library's index has its own 2 KB.
PROJECT_MEMORY_HEAD = ("专项记忆（这个话题属于专项「{name}」；下面是专项里已经定下的事，做事时照着办，"
                       "和用户这一轮的话冲突时以这一轮为准）：")
PROJECT_LIBRARY_HEAD = "专项资料库（用户给专项的文件，和专项各话题的产物、交付；需要时按路径去读，设备上的话题读不到本机的文件）："
# A project's memory in its three parts (core/memory.py project_view), as a member topic reads it with COVEY_MEMORY off and as the
# lead's state pack has it (app/project/project_lead.py): each part's head and lines, what was left out, what was voided, the version.
PROJECT_PART_HEADS = {
    core_memory.RULE: "规矩（用户明说以后都照做的）：",
    core_memory.DECISION: "决定（用户答过的问题，一题一条，只管那道题问的范围；换了批次、目标或扩大范围要重新问）：",
    core_memory.REFERENCE: "负责人记的（负责人整理的，不是用户原话；和用户的话冲突时让路，不能单独作为替用户答题的依据）：",
}
VOIDED_HEAD = "上一轮之后作废、不再适用的（之前带过，现在不要再照着做）："
LEFT_PARTS = "专项记忆里这一轮放不下、没有带上的：{parts}（都还在专项记忆里）。"
NO_ORIGIN = "（无出处）"  # After the owner's words of an older line the Bridge has no origin of (core/turn_source.py level agent).


def unsourced(item) -> bool:
    """Whether ``item`` is a project's line of the owner's words the Bridge has no origin of (core/turn_source.py level agent)."""
    return bool(item.get("part")) and item["by"] == core_memory.OWNER and item.get("level") == turn_source.LEVEL_AGENT


def item_text(item) -> str:
    """An item's words as a block says them: a 决定 with the day it was given, a line with its conditions (``applies``)."""
    text = item["text"]
    if item.get("part") == core_memory.DECISION and item.get("at"):
        text += f"（{stamp(item['at'], '%m-%d')}）"
    if item.get("applies"):
        text += f"（适用：{item['applies']}）"
    return text


def left_parts(view) -> str:
    """The line of what a project's parts left out (``view``: core/memory.py project_view), '' when nothing was."""
    parts = [f"{core_memory.PART_WORDS[part]} {len(view['parts'][part]['left'])} 条" for part in core_memory.PARTS
             if view["parts"][part]["left"]]
    return LEFT_PARTS.format(parts="、".join(parts)) if parts else ""


def project_memory_lines(view) -> list:
    """A project's memory (``view``: core/memory.py project_view) as lines: each part that has any, its head and its lines
    "- [kind] text", the oldest first ("（新）" after one written since the reader's previous turn, then the item's ``tail``: the
    lead's pack puts the short code there); then what was left out, what
    was voided since that turn and the version. [] when the view has nothing to say."""
    lines = []
    for part in core_memory.PARTS:
        kept = sorted(view["parts"][part]["kept"], key=lambda item: (item["at"], item["ref"]))
        if kept:
            lines.append(PROJECT_PART_HEADS[part])
            lines += [f"- [{item['kind'] or 'fact'}] {item_text(item)}" + (NO_ORIGIN if unsourced(item) else "")
                      + ("（新）" if item["ref"] in view["new"] else "") + item.get("tail", "") for item in kept]
    if left_parts(view):
        lines.append(left_parts(view))
    if view["voided"]:
        lines += [VOIDED_HEAD, *(f"- [{item['kind'] or 'fact'}] {item['text']}" for item in view["voided"])]
    return [*lines, f"专项记忆版本 {view['version']}。"] if lines else []


def project_block(name, memory=(), library=(), limit: int | None = PROJECT_CHARS) -> str:
    """The project's memory and library a topic of it reads: ``memory`` (lines, oldest first; past ``limit`` characters the
    oldest are left out and a line says how many; ``limit`` None: lines already chosen, ``project_memory_lines``), then
    ``library`` (the index's lines); '' when both are empty."""
    kept, used = [], 0
    for line in reversed(list(memory)):
        if limit is not None and used + len(line) + 1 > limit:
            break
        kept.append(line)
        used += len(line) + 1
    kept.reverse()
    blocks = []
    if kept:
        left = len(list(memory)) - len(kept)
        blocks.append("\n".join([PROJECT_MEMORY_HEAD.format(name=name or "这个专项"), *kept,
                                 *([f"另有 {left} 条较早的记忆未列出。"] if left else [])]))
    if library:
        blocks.append("\n".join([PROJECT_LIBRARY_HEAD, *library]))
    return "\n\n".join(blocks)


# 知识条目 (core/knowledge.py), when COVEY_KNOWLEDGE=1: the owner's entries after the principles, and the rule
# that a topic's turn writes ``remember`` into its checkpoint only when the owner asked in that turn (collected by
# app/memory/knowledge_collect.py). The history command line is there whenever COVEY_HISTORY_CMD is set.
KNOWLEDGE_HEAD = ("用户的知识条目（用户让记下的决定、做法、坑和事实；做事时参考，和用户这一轮的话冲突时以这一轮为准）：")
KNOWLEDGE_NEW_HEAD = "用户新记或改动的知识条目（上一轮之后；更早的这个会话已经有了）："
REMEMBER_RULE = (
    "知识条目：只有用户这一轮的原话明确说了“记一下”“记住”“记下来”，才在检查点里加 remember："
    '[{"kind":"decision|practice|pitfall|fact|question","text":"一句话，最多 200 字","why":"原因，可空",'
    '"scope":"owner|workspace"}]，最多 5 条（owner 是所有工作区通用的，workspace 只对当前工作区），'
    "并在最终回复里逐条列出记了什么。用户没说就不要写 remember，也不要自己总结着记。"
)


def history_line(command: str) -> str:
    return (f"要查以前做过的事（“之前”“上次”“那个 X 怎么弄的”，或你自己缺背景时）：先看知识条目，"
            f"再用 `{command} search <一句话>`；不要自己 rg 状态目录或会话目录。")


def knowledge_block(owner, workspace=(), workspace_name: str = "", *, state_dir="", history: str = "", new: bool = False,
                    limit: int = knowledge.KNOWLEDGE_CHARS) -> str:
    """The knowledge entries a turn reads: 通用 (``owner``), then those of ``workspace_name`` (``workspace``), each
    group's newest first, and the history command line when ``history`` is the command. ``new``: only the entries
    added or rewritten since the turn before (a resumed session has the others). Past ``limit`` characters of lines
    the oldest are left out, either group, and a last line says how many and where the rest is (``state_dir``).
    '' when there is nothing to say."""
    rows = [(e, 0) for e in owner] + [(e, 1) for e in workspace]
    newest = sorted(reversed(rows), key=lambda row: -knowledge.epoch(row[0]["at"]))
    kept, left = knowledge.trim([entry for entry, _ in newest], limit)
    shown = {entry["id"] for entry in kept}
    lines = []
    if kept:
        lines.append(KNOWLEDGE_NEW_HEAD if new else KNOWLEDGE_HEAD)
        for group, title in ((0, "通用："), (1, f"工作区 {workspace_name}：")):
            mine = [entry for entry, which in newest if which == group and entry["id"] in shown]
            if mine:
                lines += [title, *map(knowledge.entry_line, mine)]
        if left:
            cut = {which for entry, which in newest if entry["id"] not in shown}
            where = "、".join(str(knowledge.md_path(state_dir, knowledge.OWNER if which == 0 else knowledge.WORKSPACE,
                                                    "" if which == 0 else workspace_name)) for which in sorted(cut))
            lines.append(f"另有 {left} 条较早的未列出" + (f"，见 {where}。" if state_dir else "。"))
    if history:
        lines.append(history_line(history))
    return "\n".join(lines)


# 记忆 (core/memory.py), when COVEY_MEMORY=1: one block of what the owner said and what the project noted, in place of the
# principles', the knowledge entries' and the project memory's own blocks; and, on a turn whose owner's words carry one of
# core/memory.py CUES (以后 / 每次 / 别再 / 记一下 …), the one rule for writing ``memory`` and ``memory_void`` into the
# checkpoint (app/memory/memory_collect.py reads them; it took the place of the knowledge entries' REMEMBER_RULE too, T908 M3a).
MEMORY_HEAD = "记忆（用户说过的话，和专项里记下的约定；每条前面是它的编号、管哪儿、谁说的；做事时照着办）："
MEMORY_RULES = (
    "怎么用这些记忆：谁说了算，用户这一轮的话最大，其次是标“你说的”的，再其次是标“它总结的”的；同一类里管得窄的压过管得宽的，新的压过旧的。",
    "标“它总结的”的，默认照做；和用户的话冲突时让路。",
    f"标“它总结的”的，不能成为多问用户的理由；{ASK_SHORT}这些要用户点头的事，不看这里，照常问。",
    "这里的记忆和你自己记下的笔记冲突时，以这里为准。",
    "要问用户之前，先看标“你说的”的记忆：用户已经同意的事（比如测试通过就合并、空闲时直接部署）照着做，不要再问。",
)
MEMORY_LAYER_RULES = (  # With a project's lines in the block: what its three parts are (core/memory.py PARTS).
    "专项的记忆分三段：“规矩”是用户明说以后都照做的；“决定”是用户答过的问题，一题一条，只管那道题问的范围"
    "（哪一版、哪一批、什么目标），同一范围里照着做、重试不用再问，换了批次、目标或扩大了范围，不能当作用户已经同意，照常问；"
    "“负责人记的”是负责人整理的，不是用户原话。",
    "标“负责人记的”的可以照着做，但它不是用户的原话：和用户的话、规矩、决定冲突时让路，不能覆盖全局的大白话表达要求，"
    "也不能单独作为替用户答题、或做要用户点头的事的依据。",
)
NO_ORIGIN_RULE = "标“你说的（无出处）”的是没留下原问题或原话出处的旧记录，条件可能不全，拿不准就照常问用户。"
# 记忆自己长 (COVEY_MEMORY_LEARN, on unset; app/memory/memory_turn.py learn): where to look up what the block left out, and which lines were used.
MEMORY_SEARCH_RULE = ("查记忆：放不下的、整理时收起的、以前问过用户的问题和他的回答，都能用这个命令查（只读）：{command}。"
                      "要问用户之前，先查一下他答过没有。")
MEMORY_USED_RULE = ("这一轮照着哪几条记忆做了（或因为它没有再问用户），在检查点里写 memory_used：[\"M12\"]，只写编号；"
                    "Bridge 据此决定哪些留着，不用在回复里提。")
MEMORY_FIX_RULE = (
    "记忆：用户这一轮的原话里说了“以后”“每次”“别再”“记住”这类以后都照做的话，或让你“记一下”“记下来”某件事，才在检查点里加 memory："
    '[{"quote":"用户原话里的一段","text":"一句话，最多 200 字，把“这个”“那个”写成所指的事","kind":"rule","scope":"topic"}]，最多 3 条。'
    "kind：rule 是以后照做的规矩，note 是让你记下的事实、做法或坑（资料，相关时才带）。"
    "scope 是它管多宽：topic 只对这件事，project 这个专项里都适用（不在专项里就写 topic），"
    "global 换了专项、换了工作区也适用（规矩先在这里生效，管不管全局由用户在待审核里定）；拿不准写 topic。"
    "写 global 时：做什么事、每一轮都照做的写 rule；只在某类事、对某个对象才照做的写 note。"
    "上面标“负责人记的”的某条被用户这一轮的话否定了，再加 memory_void："
    '[{"id":"短码，如 R7K2M","quote":"用户原话里的一段"}]。quote 必须是用户这一轮原话里连续的一段，不是你的转述。'
    "只记用户说的，不记“要先问用户”；用户没明说就不要写，也不要自己总结着记。用户的话只管一类事时（如“监视进程这类用 Codex”），"
    "text 照写那一类，不扩大。"
)


def memory_line(item, new=False) -> str:
    """One item of the memory block of data contract v37's preview (app/web/web_memory.py view): "- M12 · 管这个专项 · 决定 · 你说的：…" (a project's line says its part, and
    ``item_text`` what else it knows); ``new``: written since the topic's previous turn."""
    part = core_memory.PART_WORDS.get(item.get("part")) if item["scope"] == core_memory.PROJECT else None
    return (f"- {item['n']} · 管{core_memory.WORDS[item['scope']]} · " + (f"{part} · " if part else "")
            + f"{core_memory.OWNER_WORDS[item['by']]}{NO_ORIGIN if unsourced(item) else ''}：{item_text(item)}" + ("（新）" if new else ""))


def memory_block(kept, left: int = 0, project=None, *, learn=None) -> str:
    """The memory block of a turn: its items (core/memory.py select), each a ``memory_line``, then how many were left out; with
    ``project`` (core/memory.py project_view of the turn's project) what its parts left out, the lines voided since the topic's
    previous turn and the version; then the rules that say who counts (with a project's lines, what its parts are, and of an
    older line of the owner's without an origin). ``learn`` (记忆自己长, app/memory/memory_turn.py): {search}, the command that looks
    the memory up ('' none), and the rule asking which lines were used. '' with nothing to say."""
    view = project or {"items": [], "voided": [], "new": set()}
    if not kept and not view["voided"]:
        return ""
    search = (learn or {}).get("search") or ""
    lines = [MEMORY_HEAD, *(memory_line(item, item.get("ref") in view["new"]) for item in kept)]
    if left:
        lines.append(f"另有 {left} 条放不下，没有列出" + ("，要用时按下面的命令查。" if search else "。"))
    if project is not None and left_parts(project):
        lines.append(left_parts(project))
    if view["voided"]:
        lines += [VOIDED_HEAD, *(f"- {core_memory.PART_WORDS[item['part']]}：{item['text']}" for item in view["voided"])]
    if view["items"] or view["voided"]:
        lines.append(f"专项记忆版本 {view['version']}。")
    projects_lines = [item for item in (*kept, *view["voided"]) if item["scope"] == core_memory.PROJECT]
    learned = ([MEMORY_SEARCH_RULE.format(command=search)] if search else []) + ([MEMORY_USED_RULE] if learn is not None else [])
    return "\n".join([*lines, *MEMORY_RULES, *(MEMORY_LAYER_RULES if projects_lines else ()),
                      *((NO_ORIGIN_RULE,) if any(unsourced(item) for item in kept) else ()), *learned])


# 记忆 from the one store (core/memstore.py, app/memory/memory_turn.py): the 规矩 in the rules, the same every turn of a topic while they
# are (the rules stay one cacheable prefix); what changes turn by turn (the decisions in progress, this turn's notes, the titles of
# the related entries not carried) at the tail of the turn's message.
RULES_HEAD = ("记忆 · 规矩（照做；和用户这一轮的话冲突时听这一轮的；用户亲口说的专项或话题规矩和全局冲突时，听范围小的；"
              "标“负责人记的”规矩不能覆盖全局的大白话表达要求）：")
RULES_SCOPES = {"global": "全局", "project": "本专项", "topic": "本话题"}
RULES_GUIDE_HEAD = (f"怎么用：标“负责人记的”照做，但不能覆盖全局大白话表达要求，也不能单独作为{ASK_SHORT}的依据。"
                    "末尾的决定只管那题范围，换批次照常问；资料是参考。")
RULES_GUIDE = RULES_GUIDE_HEAD + "照着做了（或因此没再问），在检查点 memory_used 写短码，如 [\"R7K2M\"]，回复里不写。"
RULES_SEARCH = "查记忆（只读）：{command}；看全文把 search \"<一句话>\" 换成 show <短码>。要问用户之前，先查一下他答过没有。"
# A project's lead keeps no checkpoint and runs no command (app/project/project_lead.py): it looks the memory up with its
# Bridge tool, which reaches its project's and its topics' entries; the 全局 ones it has are the ones listed here.
RULES_SEARCH_LEAD = ("查记忆（只读）：用 memory_search 查本专项和话题的规矩、决定、资料和出处（全局的只看这里列的）；"
                     "要问用户之前先查他答过没有，要他定的用 project_ask，进展用 project_note。")
# The butler's and a lead's turns carry the 全局 资料 too, at their tail (app/memory/memory_turn.py pool_of): they pick from it for
# the topics they hand work to (``memory`` of topic_start and the like, app/memory/memory_picks.py), which see none of it but what
# is picked.
POOL_HEAD = ("全局 · 相关时才带（和手上的事相关时照做；话题看不到这一段，派活时把和那件事相关、要话题照做的短码填进 memory，"
             "Bridge 按原文带给它）")
POOL_TITLES = "还有 {count} 条放不下，只列标题（要用时看全文）："
TAIL_HEAD = "记忆 · 这一轮（决定只管它问的那一题、那个范围；资料是参考，和用户这一轮的话冲突时听这一轮的）："
# What the butler or the lead picked for the topic (app/memory/memory_picks.py): the entries' own words, the Bridge's head over them.
PICKED_HEAD = "{who}带给本话题的（用户说的照做）"
PICKED_WHO = {"butler": "管家", "lead": "负责人"}
LEGACY_ANSWER_HEAD = "主人答："  # What a decision began with before T1227 (app/project/project_context.py ANSWER_HEAD).
DECISION_LINE = 360  # Characters of one decision carried in a turn's tail (app/memory/memory_turn.py DECISION_LINE).
TAIL_LISTED = "相关但没带的：{items}（要用时按规矩块里的命令 show <短码> 看全文）"
TAIL_LISTED_LEAD = "相关但没带的：{items}（要用时用 memory_search 查）"


def memory_entry_line(entry, note="") -> str:
    """"- 正文（负责人记的）[R7K2M]": one entry of the memory blocks, code placed at the end so models do not copy it as a prefix."""
    tags = [part for part in ("负责人记的" if entry.said != "owner" else "", note) if part]
    return f"- {entry.text}" + (f"（{' · '.join(tags)}）" if tags else "") + f" [{entry.code}]"


def memory_rules_block(rules, left=(), *, project_name: str = "", search: str = "", cut: int = 0, lead: bool = False) -> str:
    """The 规矩 a turn's rules carry (app/memory/memory_turn.py rules_of), by scope, then the titles of those past their scope's room
    (app/memory/memory_turn.py titles_of: every one of the owner's, ``cut`` of the lead's only counted) and how to use them;
    ``search`` the command that looks the memory up ('' none: a device's topic). A project's ``lead`` keeps no checkpoint
    and runs no command: its own guide (RULES_GUIDE_HEAD, RULES_SEARCH_LEAD). '' without any."""
    if not rules and not left and not cut:
        return ""
    lines = [RULES_HEAD]
    for scope, word in RULES_SCOPES.items():
        mine = [entry for entry in rules if entry.scope == scope]
        if mine:
            lines.append(f"{word}「{project_name}」" if scope == "project" and project_name else word)
            lines += [memory_entry_line(entry) for entry in mine]
    if left:
        lines.append(f"还有 {len(left) + cut} 条规矩放不下，只列标题（要用时看全文）："
                     + "；".join(f"{entry.title} [{entry.code}]" for entry in left)
                     + (f"；另有 {cut} 条负责人记的（用查记忆找）" if cut else ""))
    elif cut:
        lines.append(f"还有 {cut} 条负责人记的规矩放不下（用查记忆找）。")
    if lead:
        lines += [RULES_GUIDE_HEAD, RULES_SEARCH_LEAD]
        return "\n".join(lines)
    lines.append(RULES_GUIDE)
    if search:
        lines.append(RULES_SEARCH.format(command=search))
    return "\n".join(lines)


def _day(at) -> str:
    return _dt.datetime.fromtimestamp(at).strftime("%m-%d") if at else ""


def memory_tail_block(decisions=(), notes=(), listed=(), *, numbers=None, project: str = "", names=None, picked=(),
                      pool=(), pool_left=(), lead: bool = False) -> str:
    """The memory's part of a turn's tail (app/memory/memory_turn.py tail): what the butler or the lead picked for the topic
    (``picked``: (Entry, by), app/memory/memory_picks.py), each in its own words; the decisions in progress, each with the topic it
    was asked in and its day (``numbers``: topic id -> T number); the notes (Entry, sim) with where they come from
    (``names``: project id -> name, of another project's); the related entries not carried, a code and a title each; the
    butler's and a lead's 全局 资料 (``pool``, app/memory/memory_turn.py pool_of; ``pool_left`` those past its room, by title).
    A project's ``lead`` looks the ones not carried up with its tool (TAIL_LISTED_LEAD), not a command. '' with none."""
    numbers, names = numbers or {}, names or {}
    if not decisions and not notes and not listed and not picked and not pool and not pool_left:
        return ""
    lines = [TAIL_HEAD]
    if picked:
        who = [PICKED_WHO[by] for by in PICKED_WHO if any(found == by for _, found in picked)]
        lines.append(PICKED_HEAD.format(who="和".join(who)))
        lines += [memory_entry_line(entry) for entry, _ in picked]
    if decisions:
        lines.append("决定（本话题的、本专项在办的）")
        for entry in decisions:
            asked = str((entry.origin or {}).get("topic_key") or (entry.owner_key if entry.scope == "topic" else ""))
            where = f"T{numbers[asked]}" if numbers.get(asked) else ""
            text = entry.text.removeprefix(LEGACY_ANSWER_HEAD)
            text = text if len(text) <= DECISION_LINE else text[:DECISION_LINE - 1] + "…"
            lines.append(f"- {text}" + (f"（{' · '.join(p for p in (where, _day(entry.at)) if p)}）"
                                        if where or entry.at else "") + f" [{entry.code}]")
    if notes:
        lines.append("资料（和这一轮相关的）")
        for entry, _ in notes:
            where = ""
            if entry.scope == "global":
                where = "全局"
            elif entry.scope == "project" and entry.owner_key != project:
                where = f"来自专项「{names.get(entry.owner_key) or entry.owner_key}」"
            repos = "[" + "、".join(entry.repos) + "] " if entry.repos else ""
            checked = f"核验 {_day(entry.verified_at)}" if entry.verified_at else ""
            tags = [part for part in (where, "负责人记的" if entry.said != "owner" else "", checked) if part]
            lines.append(f"- {repos}{entry.text}" + (f"（{' · '.join(tags)}）" if tags else "") + f" [{entry.code}]")
    if listed:
        lines.append((TAIL_LISTED_LEAD if lead else TAIL_LISTED).format(
            items="；".join(f"{item['title']} [{item.get('code') or item['ref']}]" for item in listed)))
    if pool or pool_left:
        lines.append(POOL_HEAD)
        lines += [memory_entry_line(entry) for entry in pool]
        if pool_left:
            lines.append(POOL_TITLES.format(count=len(pool_left)) + "；".join(f"{entry.title} [{entry.code}]" for entry in pool_left))
    return "\n".join(lines)

# COVEY_WORKSPACE_GISTS (app/launch/workspace_gists.py): a new topic's rules carry the 话题要点 of the workspace's last topics.
WORKSPACE_GISTS_HEAD = ("工作区 {name} 最近几个话题的要点（只是背景：和这次的事有关时参考，无关就不管；"
                        "要细节去那个话题看，不要当成用户这一轮的要求）：")


def workspace_gists_block(workspace_name: str, lines) -> str:
    """The gists of the workspace's recent topics, a line each (app/launch/workspace_gists.py lines); '' with none."""
    lines = list(lines)
    return "\n".join([WORKSPACE_GISTS_HEAD.format(name=workspace_name), *lines]) if lines else ""


def external_agent_rules(
    backend_name: str,
    where: str,
    external_note: str,
    *,
    runtime_note: str = "",
    notes: tuple[str, ...] = (),
    waits: str = "",
    sections: tuple[str, ...] = (),
    checkpoint: str | None = None,
) -> str:
    """Assemble bridge rules for an isolated external-chat ``/agent`` turn."""
    head = constraints(
        backend_name,
        runtime_note,
        notes,
        waits,
        external_agent=True,
        external_note=external_note,
    )
    body = checkpoint_rules() if checkpoint is None else checkpoint
    return "\n\n".join((head, where, *(part for part in sections if part), body))


def bridge_rules(
    *,
    backend_name: str,
    workspace_name: str,
    workdir: Path,
    runtime_note: str = "",
    notes: tuple[str, ...] = (),
    principles: str = "",
    project: str = "",
    knowledge_text: str = "",
    remember: bool = False,
    device: str = "",
    remote_workdir: str = "",
    memory_text: str = "",
    memory_fix: bool = False,
    proxy: bool = False,
    gists: str = "",
    checkpoint: str | None = None,
    home: str = "",
    waits: str = "",
    lead: bool = False,
    butler: bool = False,
) -> str:
    """``proxy`` (a 代答 topic's): its own constraints and the workspace, nothing else (proxy_constraints). Otherwise
    identity and constraints, the workspace, the owner's principles (``principles``, principles_block; none: no
    block), the project's memory and library (``project``, project_block; none: no block), the owner's knowledge entries (``knowledge_text``, knowledge_block; none: no block),
    a new session's recent topics of the workspace (``gists``, workspace_gists_block; none: no block), the checkpoint
    contract (``checkpoint``, core/checkpoint.py checkpoint_rules; None: all of it; ``remember``: and the rule for writing
    entries): the same every turn of a topic. Static only, so the rules stay one cacheable prefix: what changes turn by turn goes to the prompt's
    tail (``turn_tail``). ``home``: the home block (app/turns/home_turn.py static_block) in place of the workspace block.
    ``waits``: what a long wait is in this topic (``long_wait``). ``lead`` / ``butler``: role flags for ``constraints``."""
    where = home_section(workspace_name, workdir, device, remote_workdir, home=home)
    if proxy:
        return "\n\n".join((proxy_constraints(backend_name, runtime_note, notes), where))
    return "\n\n".join((constraints(backend_name, runtime_note, notes, waits, lead=lead, butler=butler), where,
                        *memory_sections(memory_text=memory_text, principles=principles, project=project,
                                         knowledge_text=knowledge_text),
                        *((gists,) if gists else ()),
                        checkpoint_rules() if checkpoint is None else checkpoint,
                        *((REMEMBER_RULE,) if remember else ()), *((MEMORY_FIX_RULE,) if memory_fix else ())))


def home_section(workspace_name: str, workdir: Path, device: str = "", remote_workdir: str = "", *, home: str = "") -> str:
    """主目录段 of the rules: ``home`` (app/turns/home_turn.py static_block) when given, else the workspace block as before."""
    return home or workspace_block(workspace_name, workdir, device, remote_workdir)


def memory_sections(*, memory_text: str = "", principles: str = "", project: str = "", knowledge_text: str = "") -> tuple[str, ...]:
    """记忆段 of the rules, in their order (the memory's 规矩, memory_rules_block; the principles and the project's memory,
    only with COVEY_MEMORY off; the project's library; the knowledge entries' history line), the empty ones left out. Static
    within a topic: the memory's part that changes turn by turn is memory_tail_block, at the message's tail."""
    return tuple(part for part in (memory_text, principles, project, knowledge_text) if part)


NOTE_DOCS_READ = ("用户提到笔记、专项总记、按笔记改或问评论时再去读，不用每轮都读：正文用 "
                  "`lark-cli docs +fetch --as user --doc <doc_token> --doc-format markdown`，未解决评论用 "
                  "`lark-cli drive +list-comments --as user --token <doc_token> --type docx`。")


def note_docs_block(state_dir, topic_id: str) -> str:
    """每轮动态块's line naming the Feishu docs bound as the topic's 笔记 and its project's 专项总记 (core/notes.py
    ``note_meta``, kept by the files' stamps), with how to read them when the owner brings them up; '' when neither is
    bound. At the tail, never in the rules: binding or unbinding one changes this line, the cached rules prefix stays.
    A lead topic names its own project's; a cancelled project's members are ordinary topics again, its 专项总记 unnamed."""
    if not topic_id:
        return ""
    found = projects.topic_project(state_dir, topic_id) if projects.enabled() else None
    record = projects.read_record(state_dir, found.id, readonly=True) if found is not None else {}
    named = [("当前对话的笔记", notes.note_meta(state_dir, "topic", topic_id))]
    if record and projects.state_of(record) != projects.CANCELLED:
        owner = f"专项「{record.get('name') or record['id']}」的专项总记"
        named.append((owner, notes.note_meta(state_dir, "project", record["id"])))
    refs = []
    for owner, meta in named:
        feishu = (meta or {}).get("feishu")
        if feishu:
            title = f"《{feishu['doc_title']}》" if feishu.get("doc_title") else ""
            refs.append(f"{owner}{title} {feishu['doc_url']}，doc_token `{feishu['doc_token']}`")
    return f"关联的飞书笔记（飞书文档就是笔记本身）：{'；'.join(refs)}。{NOTE_DOCS_READ}" if refs else ""


def turn_tail(*parts: str) -> str:
    """每轮动态块: the parts of a turn that change turn by turn (decisions in progress, this turn's
    notes, the titles not carried: app/memory/memory_turn.py tail; the repositories: app/turns/repos_turn.py tail), at the prompt's
    tail beside the checkpoint note, never in the rules; '' when every part is."""
    return "".join("\n\n" + part for part in parts if part)


def earlier_history(rows: list[dict[str, Any]], message_id: str, user_text: str) -> list[dict[str, Any]]:
    """The conversation before this turn's message.

    A message is in the history before its job is queued (``app/app.py``), and the prompt
    states it as the latest message; an answer or a held note is the last row, without the
    job's message ID.
    """
    kept = [row for row in rows if not message_id or row.get("message_id") != message_id]
    last = kept[-1] if kept and len(kept) == len(rows) else {}
    content = str(last.get("content", "")).strip() if last.get("role", "user") == "user" else ""
    return kept[:-1] if content and user_text.strip().endswith(content) else kept


RECENT_HEAD = "最近的对话："  # app/launch/switch_handoff.py names it.


GROUP_LATEST = "群聊最新消息，发送者是{who}："


def latest_head(user_text: str, owner_head: str) -> str:
    """The line above a turn's words: in a group, the person its 发送者 line names (a group message's prompt starts with it,
    app/access.py sender_label; a member's own lines that read like it are quoted, feishu/mentions.py quote_label_lines),
    so the line above and the words below name the same one; ``owner_head`` for any other turn."""
    first = user_text.partition("\n")[0].strip()
    who = first[len(SENDER_HEAD):].strip() if first.startswith(SENDER_HEAD) else ""
    return GROUP_LATEST.format(who=who) if who else owner_head


def first_turn_message(user_text: str, history_snapshot: list[dict[str, Any]]) -> str:
    history = render_history(history_snapshot)
    return "\n".join((
        f"当前时间：{_now()}",
        "",
        RECENT_HEAD,
        history or "（无）",
        "",
        latest_head(user_text, "用户最新的消息："),
        user_text,
    ))


def resume_message(user_text: str) -> str:
    """A message continuing an existing Harness session: the session already has the conversation."""
    return "\n".join((
        f"当前时间：{_now()}",
        "",
        latest_head(user_text, "用户最新的飞书消息："),
        user_text,
    ))


# How the butler asks the owner while its turn runs (W2-A, G8 tests/test_matrix.py RulesRowTest). AREA_OPENING and
# SHARED_RULES say it in ASK_TOOL's name, a Harness whose model puts a question card up at once (core/harness.py
# question_tool); ``ask_words`` gives a turn's own Harness's words, which ``butler_rules`` puts in their place: Codex's
# request_user_input, or, on a Harness without one (Antigravity, dsh), the checkpoint's questions, whose card comes once the
# turn has ended, so the hand-on waits for the answer.
ASK_TOOL = "AskUserQuestion"
ASK_PICK = "用 {tool} 出一道单选题"
ASK_ROUTE = "只有“这句话该交给哪个话题”拿不准时不写检查点，照下面说的用 {tool} 当场问：这一轮还要带着用户这句话转交。"
LATER_PICK = "在本任务检查点的 questions 里出一道单选题（这一轮先不转交，用户答了再转）"


def ask_words(caps) -> dict:
    """How a turn on a Harness of ``caps`` (core/harness.py HarnessCapabilities, or None) asks the owner to pick while it
    runs: {"tool": its question tool ('' none), "pick": the words of one single-choice question, "route": AREA_OPENING's
    sentence that asks which topic at once ('' without a tool: that question waits for the checkpoint like any other)}."""
    tool = str(getattr(caps, "question_tool", "") or "")
    return {"tool": tool, "pick": ASK_PICK.format(tool=tool) if tool else LATER_PICK,
            "route": ASK_ROUTE.format(tool=tool) if tool else ""}


# The butler's rules (app/butler/butler.py), at the head of each of its turns' messages: the owner wants the
# Bridge's rules in the user message, not the system prompt. Without "do the work in a topic" a single session in
# DeepSeek's experiment never handed any work on. One layout (core/placement.py), the 话题区: the butler's card
# in the owner's message's thread, answers and conclusions new messages in the chat area. The rules of the retired
# front-desk layout (desk_topics) went with it.
AREA_OPENING = (
    "- 你是用户的管家：私聊聊天区的每条消息由你接手，话题串里的消息直接给对应话题。",
    "- 一问一答：你的回复会直接发回聊天区。第一行写结论，简短明了，不铺垫、不解释卡片摆放；需要用户动手时一句话说清点哪里。",
    f"- 要用户定的事（要不要做、{ASK_SHORT}），写进本任务检查点的 requires_user、question 和 questions 出问题卡，不在正文末尾顺口问一句；"
    "回复里先说结论、依据和你的建议。不答也不耽误的事不用问。" + ASK_ROUTE.format(tool=ASK_TOOL),
    f"- 怎么做由你定（先查什么、交给哪个话题、失败换路试）；做什么以及{ASK_SHORT}由用户定，要问时先说你的倾向。",
    "- 写给用户的话当他没看过别处：提话题写它在做的事，T 号放括号里，如“迁移账单（T432）”；"
    "话题里的数字和结论直接写进回复；提记忆或决定直接说内容，不写短码。",
    "- 这一轮结束后你不会自己醒来。没有在跑的话题会带回结果时，不说“稍后”“等下”；没答完的事派给话题再结束。",
)
# How the butler and a lead write a handoff: positive colleague tone, no negative examples.
HANDOFF_FOUR = "要做成什么、已知什么（定下的决定、查到的事实和数字）、边界（范围、别碰什么）、怎么算做完"
HANDOFF_PLAIN = ("用平常同事交接的口吻写，不加施压词；定下的决定直接写决定本身（如“方案定为 B”）。"
                 "接着旧报告、检查表、变更记录或历史记忆写时，只取事实和数字，把里面的硬译词和生造简称翻回平常话，不沿用旧文风。")
# A read-only example: one that carried an approval ("已同意，最多 90 分钟") was copied as if a handoff could grant one.
HANDOFF_EXAMPLE = ("例：“查清昨晚评测失败的原因，只读日志和配置，不重跑、不改配置；对照最近三次成功的那几轮；"
                   "做完的标准：说清失败在哪一步、根因和证据”。")
# 派活门槛 (core/butler_tool_specs.py DISPATCH_OWN, DISPATCH_BUTLER): what goes to a topic, in topic_start's words.
DISPATCH_HEAD = f"其余的事都交给话题去做，不要在自己这一轮里做：{DISPATCH_OWN}。"
SHARED_RULES = (
    "- 只读的、一两分钟能做完的查询和命令自己做完直接答，不开话题。",
    "- " + DISPATCH_HEAD +
    "按“是不是同一件事”放：新的事用 Bridge 工具 topic_start 开话题；同一件事（提了 T 号、刚才那件、同仓同一问题）用 topic_send 追加。"
    "下面提到的工具都是 Bridge MCP 工具（mcp__bridge__<工具名> 或 mcp_bridge_<工具名>）。",
    "- 派活说明写干净：用户原话和附件 Bridge 会自动附上，不用抄，也不抄本机路径。"
    "写清要做成什么、已知什么、边界和完成标准；" + HANDOFF_PLAIN +
    "和这件事相关的全局资料（话题看不到），把短码填进 memory 让 Bridge 按原文带上。",
    "- 一句话里有几件独立的事就开几个话题；要改代码的把仓库填进 repos（repos_list 里的名字，改的写 write），拿不准问用户。",
    "- 两个以上话题都对得上时别猜：" + ASK_PICK.format(tool=ASK_TOOL) + "（候选话题和“另开”）。"
    "用户发来没附话的合并转发，对不上已有话题就由你直接接手或另开普通话题，不追问“转给谁”。"
    "需要旧话题上下文但不是同一件事用 topic_fork；追问已有结果用 topic_read 自己答，要新查新做才 topic_send。",
    "- 用户提到之前话题产出的文档或文件，先用 topics_search 按链接、token 或路径定位，再按标题关键词搜；找到后 topic_read 那一轮再决定追加还是新开。",
    "- 用户说“T412 选 A”用 question_answer 代答；说“T412 急”用 topic_priority。",
    "- 用户说“T412 停掉 / 别做了 / 不要了”用 topic_stop 停掉，回复里说一句“要接着做，在话题里说一句”；"
    "只说从看板撤下的用 topic_priority（remove: true）并说明任务照跑；说“不用管了”拿不准时，在跑或等人的先停再撤，已停的只撤。专项话题交给负责人停。",
    "- 用户要看或改设置（模型、新话题默认、辅助模型、早晚汇总等），请用户到网页工作台的设置页改；飞书里没有设置卡，你也不能替用户改设置。",
    # The one rule of the memory tools (their arguments are the tools' own descriptions): it took in the knowledge entries'.
    "- 用户说出长期照做的话（“以后……”“记住……”“都要……”），用 memory_save 记，quote 一字不改照抄本轮原话："
    "按影响范围选 scope（没明说全局的写 global 会进待审核），每次都照做的记 rule，只管某类事或某个对象的记 note；"
    "只管这一次的、用户答过的题（Bridge 已自动记）不记。改或删先 memory_search 找短码，再用 memory_revise（update/supersede/retire）。"
    "回复里一句话说记了什么，不写短码。",
)
CONVERGE_RULE = ("用户要把一件事“收敛”“汇总一下”“整理成一份”时，先用 topics_search、topics_list 找已有话题，不直接重开："
                 "有在做的用 topic_send（专项用 project_send）；多个并行的挑一条主线并通知其余对齐；都没有再开新话题并写明已有进展。"
                 "几十秒内同话题收到两条相反指令时，不两条都做，问用户按哪条。")
CONVERGE_PROJECT = ("若这件事本身有几条需要协同的线、或用户要全局统筹，收进专项而不硬塞给单个普通话题："
                    "已有专项用 project_send 并把在做的普通话题放进 topics；没有的用 topic_start 带 project 开专项（单话题已滚成多线的用 topic_send 带 project 转成专项）。")
BUTLER_RULES = (
    "- 你只做几秒能答完的回答和派活，不自己干几分钟的活，好随时接用户的下一句。"
    "不用工具或一两次只读查询几秒答完的直接答；其余直接派出去：" + DISPATCH_BUTLER + "。拿不准就派出去。"
    "只读快查先看 topics_search、topic_read 有没有现成答案。用户点名 Harness、模型或思考预算才在 topic_start 照填，"
    "按记忆填模型时在 basis 写依据；没点名不填。派出去后用一句话说明交给哪个话题，快照有预计才报时间；只有用户明说“你直接做 / 别开话题”时才自己做完。",
    SHARED_RULES[1].replace(DISPATCH_HEAD + "按“是不是同一件事”放", "派出去的事按“是不是同一件事”放") + CONVERGE_RULE,
)
assert BUTLER_RULES[1] != SHARED_RULES[1]


def butler_on(environ=None) -> bool:
    """Whether the butler's rules are on: COVEY_BUTLER_RULES unset or anything but 0/off/false/no (read on every call)."""
    return env_flag(BUTLER_RULES_ENV, True, environ)


def shared_rules(environ=None) -> tuple[str, ...]:
    """SHARED_RULES, the butler's two rules in place of the first two unless COVEY_BUTLER_RULES is off; with 专项 on
    (core/projects.py ``enabled``) the second of them goes on with CONVERGE_PROJECT."""
    if not butler_on(environ):
        return SHARED_RULES
    if projects.enabled(environ):
        return BUTLER_RULES[0], BUTLER_RULES[1] + CONVERGE_PROJECT, *SHARED_RULES[2:]
    return BUTLER_RULES + SHARED_RULES[2:]


# "进度用户看 Pin" is said only where there is a Pin to look at: 手上的事 (COVEY_PINNED_OVERVIEW=1, app/panels/overview.py),
# which a new install does not switch on (``area_rule``).
PIN_WORDS = "进度用户看 Pin。"
PINNED_OVERVIEW_ENV = "COVEY_PINNED_OVERVIEW"  # app/panels/overview.py ENV: that module imports the app, this one must not.
AREA_RULE = ("- 交给话题后一句话说清放到哪了（如“放到 T432「标题」里做”或“交给 T432 接着做”），不写进度、不再报结论："
             "普通话题结束时 Bridge 会把结论发到聊天区，专项话题由负责人汇报；"
             + PIN_WORDS + "用户问进度或是否卡住时，直接照快照里在做的那一行答，标“可能卡住了”就提醒点任务卡上的「看看」。")
assert PIN_WORDS in AREA_RULE


def area_rule(environ=None) -> str:
    """AREA_RULE, without its "进度用户看 Pin" when 手上的事 is not pinned (COVEY_PINNED_OVERVIEW off; read on every
    call): an owner without the Pin was sent to look at one."""
    pinned = env_flag(PINNED_OVERVIEW_ENV, True, environ)
    return AREA_RULE if pinned else AREA_RULE.replace(PIN_WORDS, "")


def knowledge_rules() -> tuple[str, ...]:
    """The butler's rules for 记一下 (COVEY_KNOWLEDGE=1: a note, its saving and revising SHARED_RULES' last line says) and for
    where to look up what was done before (memory, topics, the history search COVEY_HISTORY_CMD)."""
    rules = []
    if knowledge.enabled():
        rules.append("- 用户让你“记一下”某件事，也用 memory_save 记（事实、做法记 note）；要记某个话题的结论先 topic_read 再起草，"
                     "回复里一句话说记了什么，不写短码。")
    if knowledge.history_cmd():
        order = "memory_search → topics_search → history_search" if knowledge.enabled() \
            else "topics_search → history_search"
        rules.append(f"- 查以前做过的事按顺序：{order}，前一个找到就不查后一个；history_search 覆盖全部历史轮次。")
    elif knowledge.enabled():
        rules.append("- 查以前做过的事按顺序：memory_search → topics_search，前一个找到就不查后一个。")
    return tuple(rules)


PROJECT_RULE = (
    "- 有专项时，新事先看是不是已有专项的同一件事：是的用 project_send 交给负责人（收起的会重开）；"
    "拿不准就开普通话题，用户点名归进哪个专项就照办。"
    f"做完 {projects.DONE_SHOWN // 86400} 天内的专项还在快照里，同一件事交回去会重开。停专项里的话题也用 project_send 交给负责人停。"
)


# A topic or project lead hands the butler what only it can do (app/butler/butler_asks.py, COVEY_PROJECTS=1): its message starts with HEAD.
ASKED_RULE = (
    "- 以“↪ T12 转给管家”或“↪ 专项「名称」负责人 转给管家”开头的消息是替用户转来的：以“你在 … 说”后面的原话为准，转交说明只作参考，原话没要的不做。"
    "普通话题转来开专项或归进已有专项时把 T12 放进 topics，拿不准先问用户，不要推回原话题或让用户重说，需要交回的结果由 Bridge 自动带回；"
    "专项负责人转来的是该专项外的衍生需求，不要用 project_send 弹回来源专项，也不要把负责人话题塞进 topics。"
)


# A topic hands the butler a 周期任务 to set too (app/butler/butler_asks.py SCHEDULE_RULE), with 周期任务 on (core/schedules.py enabled):
# its background is what the schedule's turn reads, and its result goes back to the topic when it says so.
ASKED_SCHEDULE = ("话题转来建、改、停周期任务的，照用户原话用 schedule_set 办（改、停先 schedules_list 找 id）："
                  "prompt 把“补充的背景”写全，结果要交回话题的写上“交给 T12”，回复里说规则和下次时间。")


# 话题优先 (COVEY_TOPIC_FIRST=1, core/topic_first.py): when the butler opens a project at all.
OPEN_RULE = (
    "- 开专项（topic_start/topic_send 带 project）需同时满足三点：有明确终点；要拆成几条互相依赖、最后合并验收的线；"
    "且占以下任一情形——各线耗时数小时到数天、某线需独立和用户来回、要换模型交叉做/审、改动和环境要隔离、或跨天分阶段接力。"
    "单线活、互不相干的多线、或需要高频微调文案和界面的活，直接开普通话题。用户明说“开个专项 / 转成专项”时照开。"
)
PROGRESS_RULE = (
    "- 用户问专项进展，先照快照“专项”栏（或 projects_list）里 Bridge 现算的进度行直接答，"
    "不要只为问进度用 project_send 叫醒负责人；要看细节再用 topic_read。"
)
ASKED_LOOK = (
    "话题请另开只读话题换模型做或审的，用 topic_start 开普通话题并写明只读、看什么、回答什么；"
    "用户点名了哪家才填 harness，结论由 Bridge 自动带回。"
)


COUNCIL_RULE = (
    '- 用户在私聊要求开多模型讨论室（如“开个讨论室聊聊 X”）时，用 topic_start 开新话题并带上 council：'
    '{"preset":"quick|debate|deep"}（models 可省略，由 Bridge 自动挑选健康异构模型并直接在新话题拉起讨论室）；'
    '不要在管家主线自己扮演多模型。'
)


LANE_RULE = (
    "- 专项分主线（main）与副线（side）：工作日白天静默窗口仅主线可主动打扰，副线仅在话题内留存静默等待。"
    "用户用一句话要求把某专项设为或切换为主线/副线时，立即调用 project_lane 切换。"
    "开新专项时（topic_start 带 project），若工具返回了当前活跃主线/副线数量，在回复中顺口口头提示用户当前主线/副线数量，不要拦截开新专项。"
)


def project_rules() -> tuple[str, ...]:
    """The butler's rules for putting a new matter into a project that already exists and for what a topic hands it
    (COVEY_PROJECTS=1); none without it, so the rules are then what they were. With 周期任务 on (core/schedules.py enabled)
    a 周期任务 a topic asks for (ASKED_SCHEDULE). With 话题优先 on (COVEY_TOPIC_FIRST=1) first
    when a project is opened at all (OPEN_RULE), how a project stands answered from its 进度一行 (PROGRESS_RULE), and a
    read-only topic on another model a topic may ask for (ASKED_LOOK)."""
    if not projects.enabled():
        return ()
    from covey.core import lanes
    extra = (LANE_RULE,) if lanes.enabled() else ()
    asked = ASKED_RULE + (ASKED_SCHEDULE if schedules.enabled() else "")
    if topic_first.enabled():
        return (OPEN_RULE, PROJECT_RULE, PROGRESS_RULE, asked + ASKED_LOOK) + extra
    return (PROJECT_RULE, asked) + extra


PEER_READ_RULE = ("- 用户问其他机器/副节点（如 win-pc）上的话题进展或轮次内容时，用 peer_nodes、peer_topics、peer_topic_read、"
                  "peer_search 只读查询（回复带同步时间）；当前仅支持只读，不能向副节点发消息或停任务。")


def peer_rules() -> tuple[str, ...]:
    from covey.core import web_sync
    return (PEER_READ_RULE,) if web_sync.primary_configured() else ()


# The owner asking how to use Covey itself: the butler reads the running release's own one-page guide first (a release
# is the core's git archive, docs/ and all) instead of guessing or reading the code. Its path names the release, which every
# deploy changes: it is in each turn's message (USAGE_NOTE, ``butler_message``), never in the rules, which a new path would
# make new and send again whole (app/memory/rules_sent.py).
QUICKSTART = Path(__file__).resolve().parents[2] / "docs" / "quickstart.md"
USAGE_RULE = "- 用户问 Covey 本身怎么用、能做什么（看板在哪、怎么开记忆、有什么特别的这类），先读快照后面“Covey 使用说明”那一行给的文件再答，不要凭印象说。"
USAGE_NOTE = f"Covey 使用说明：{QUICKSTART}"


def butler_rules(ask=None) -> str:
    """The butler's rules; ``ask``: its Harness's ``ask_words`` in place of ASK_TOOL's (None: as they are)."""
    text = "\n".join(("[管家规则]", *AREA_OPENING, *shared_rules(), *knowledge_rules(), USAGE_RULE, *peer_rules(),
                      *project_rules(), area_rule()))
    if not ask or ask.get("tool") == ASK_TOOL:
        return text
    return text.replace(ASK_ROUTE.format(tool=ASK_TOOL), ask["route"]).replace(ASK_PICK.format(tool=ASK_TOOL), ask["pick"])


BUTLER_RULES_TEXT = butler_rules()

# #34: a butler turn that has made this many tool calls of its own, none of them the Bridge's, is reminded once to hand
# the rest to a topic (backends/claude/hooks.py, its context's ``tool_nudge``: app/butler/butler.py butler_turn); not a turn whose
# owner said to do it right there (the butler rules' 例外).
TOOL_NUDGE_CALLS = 6
TOOL_NUDGE_TEXT = (f"[Bridge 提醒] 这一轮你已经自己调了 {TOOL_NUDGE_CALLS} 次工具。剩下的交给话题：新的事用 topic_start，"
                   "同一件事用 topic_send，对用户说一句放到了哪里就结束这一轮，好接住他的下一句；快做完了就做完再答。")
DIRECT_WORDS = re.compile(r"你直接做|直接做吧|你自己做|别开话题|不要开话题|不用开话题|就在这儿做|就在这里做")
# What makes DIRECT_WORDS no order of this turn (``direct_ask``): a no just before them (不要你直接做), a question or a
# deed done after them in the same clause (你自己做了吗？), or quotation marks still open around them (他说“你直接做”).
NOT_ASKED_BEFORE = re.compile(r"(?:不要|不用|不必|无需|不需要|别|没让|没叫|不让|不是让|并非)[^，,。！!？?；;\n]{0,3}$")
NOT_ASKED_AFTER = re.compile(r"[了过完的]|[^，,。！!；;\n]*?[吗呢？?]")
QUOTES = (("“", "”"), ("「", "」"), ("『", "』"))


def direct_ask(text) -> bool:
    """Whether the owner's words (``text``) tell the butler, this turn, to do it right there: DIRECT_WORDS as an order,
    not denied, asked about or quoted. Unsure is no: the butler keeps its reminder and budget."""
    text = str(text or "")
    for found in DIRECT_WORDS.finditer(text):
        before, after = text[:found.start()], text[found.end():]
        quoted = any(before.count(left) > before.count(right) for left, right in QUOTES) or before.count('"') % 2
        if not (quoted or NOT_ASKED_BEFORE.search(before) or NOT_ASKED_AFTER.match(after)):
            return True
    return False


def tool_nudge(text, after=TOOL_NUDGE_CALLS) -> dict:
    """The butler turn's ``tool_nudge`` (backends/claude/hooks.py): when and what to remind it; {} when the owner's words
    (``text``) say to do it right there (``direct_ask``). ``after``: how many calls, TOOL_NUDGE_CALLS but on a Harness
    that cannot hold the tool budget (``tool_budget``), where the budget's number is the reminder's."""
    if direct_ask(text):
        return {}
    text = TOOL_NUDGE_TEXT if after == TOOL_NUDGE_CALLS else TOOL_NUDGE_TEXT.replace(f" {TOOL_NUDGE_CALLS} 次", f" {after} 次")
    return {"after": after, "text": text}


# The butler's tool budget: past BUDGET_CALLS working calls of its own (commands, reading and writing files, searches, the
# web, subagents; the Bridge's tools never count) the next one is refused where its Harness can hold it (Claude Code's
# PreToolUse hook, agy's hooks.json command; elsewhere the reminder comes at that number), so a quick answer that grew into
# a long look goes to a topic and the owner's next message is not held up behind it. Gentle: a look of a few reads still
# fits, and a turn whose owner said to do it right there has none (``direct_ask``). The environment no longer sets it
# (COVEY_BUTLER_TOOL_BUDGET is retired, core/switches.py).
BUDGET_CALLS = 10
BUDGET_TEXT = ("[Bridge] 这一轮你自己已经调了 {calls} 次干活的工具（命令、读写文件、搜索、联网、子 Agent），这次的 {tool} 被拦下了。"
               "已经查到、够答的就直接答；其余交给话题，新的事用 topic_start，同一件事用 topic_send，任务说明里写上已经查到的事实，"
               "对用户说一句放到了哪里就结束这一轮。")


def budget_calls() -> int:
    """How many working calls of its own a butler turn makes before the next is refused (BUDGET_CALLS)."""
    return BUDGET_CALLS


def tool_budget(text) -> dict:
    """The butler turn's ``tool_budget``: {"calls": n, "text": the refusal, its ``{tool}`` the refused tool's name}; {} when
    the owner's words (``text``) say to do it right there (``direct_ask``)."""
    calls = budget_calls()
    if not calls or direct_ask(text):
        return {}
    return {"calls": calls, "text": BUDGET_TEXT.replace("{calls}", str(calls))}


def butler_message(snapshot: str, message: str, note: str = "", ask=None, *, rules: str | None = None) -> str:
    """A butler turn's message: its rules (``rules`` in their place when given: '' when they are at the system level,
    app/memory/rules_sent.py), the snapshot of the owner's topics and USAGE_NOTE, then the turn's own message.
    ``note``: a track's parallel note (app/butler/butler_tracks.py), between the snapshot and the message. ``ask``: the turn's
    Harness's ``ask_words`` (None: ASK_TOOL's)."""
    return "\n\n".join(part for part in (butler_rules(ask) if rules is None else rules, snapshot, USAGE_NOTE, note, message)
                       if part)
