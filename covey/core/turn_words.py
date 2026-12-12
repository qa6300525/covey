"""The words the cards, the pinned board and the butler say about a turn and a topic, in one place.
Each table keeps the words its readers showed before; which of them should read alike is the owner's
choice, not this module's.

- ``OUTCOME_LINES``, ``outcome_line``: a task card's status line once its run ended (cards/review.py), 有结果
  among them, and ``TONES``, the state key a card colours a status line's first word by; ``FOLLOW_UP``: where an answered question went, by its follow-up task's state (cards/question_cards.py);
- ``STATES``: how an ended turn reads on a topic status card and its Pin (app/panels/status_cards.py), 做完 among them,
  已停止 for a stopped one (core/board_read.py BOARD_RESULTS);
  ``answer_head``: the status line's word atop a 话题区's answer card in its thread (有结果);
  ``BOARD``: how its other rows read there (在做, 排队, 等你);
- ``RESULTS``: how one reads in the butler's snapshot (app/butler/butler.py), 做完 among them, 停住了 and 已停止 too
  (core/board_read.py BOARD_RESULTS: the board's results, the snapshot's too);
- ``DIGEST_START``: how 早晚汇总 (cards/digest.py) says a task waits for the owner to start it (waiting_workspace);
  ``START_LINE`` what such a row says it waits for on the 看板 and 手上的事, the butler's snapshot too, and ``START_ACT``
  its button (core/board_read.py waits: every 等我 opens the card it is acted on);
- ``GROUP_NAMES``: the butler's groups of topics, its snapshot's and its tools' (app/butler/butler.py,
  app/butler/butler_tools.py);
- ``START_PHASE``, ``SEED_PHASE``, ``UNSET_PHASES``: the phases a running task shows before its model wrote one
  (core/longtask.py TaskMonitor), as the status line, the board and the butler's tools read them;
  ``BLANK_PHASES``, the status card's, also takes an empty phase as none;
- ``request_line``: the round's request in one line (the status card's line, the answer card's "你问" block, a
  topic's title without one of the butler's: core/topics.py topic_title); ``bridge_title``: how a turn the Bridge started
  reads there and as a card's title (cards/streaming.py card_title_for_question), never its ``[Bridge 唤醒]`` orders.

- ``defers``: a butler reply that says it will come back later ("稍后", "等下", "我去查") and names no topic that would
  bring it back; ``UNFOLLOWED`` the line the Bridge adds under such a reply when its turn handed nothing to a topic
  (app/butler/butler_reply.py unfollowed, #25).
- ``left_to_owner``: the words of a topic's reply that leaves a choice to the owner ("你定了我再开工") when its turn
  asked nothing; app/turns/runs.py makes it the turn's question card.

Standard library only, importing nothing of the Bridge's.
"""
from __future__ import annotations

import re

# The words of docs/ui.md 第 3 节 (core/look.py STATES; tests/test_look.py checks they are its words): no mark before
# them, a card colours them (cards/task_status.py, cards/ui.py state_word).
OUTCOME_LINES = {"done": "有结果", "failed": "停住了", "cancelled": "已停止", "waiting_user": "等你"}
# A status line's first word as a key of core/look.py STATES: how a card colours it.
TONES = {"有结果": "result", "停住了": "stopped", "已停止": "cancelled", "等你": "waiting", "在做": "running",
         "可能卡住": "stuck", "排队": "queued", "做完": "done"}
RUNNING, STUCK = "在做", "可能卡住"
FOLLOW_UP = {"queued": "排队", "running": "在做", "done": OUTCOME_LINES["done"], "failed": OUTCOME_LINES["failed"],
             "cancelled": OUTCOME_LINES["cancelled"], "interrupted": "停住了", "waiting_user": "又提了问题"}
STATES = {"done": "做完", "failed": "停住了", "interrupted": "停住了", "cancelled": "已停止"}
BOARD = {"running": "在做", "queued": "排队", "waiting": "等你"}
RESULTS = {"done": "做完", "failed": "停住了", "interrupted": "停住了", "cancelled": "已停止"}
DIGEST_START = "等你开工"
START_LINE = "等你在启动卡上点开始"
START_ACT = "去开始"
PLAIN_WAIT_LINE = "在等你回复"
# The butler's groups say the board's words (docs/ui.md 3, core/look.py STATES and GROUP_WORDS): the words the butler
# reads are the words it says back (#48).
GROUP_NAMES = {"waiting": "等你", "result": "有结果没看", "running": "在做", "recent": "最近", "": "更早"}
START_PHASE = "处理本轮请求"  # TaskMonitor's phase before the checkpoint names one.
# The phase written to a run's checkpoint before its model writes one (app/turns/worker.py): the status line names none.
SEED_PHASE = "准备处理本轮请求"
SEED_NEXT = "检查任务要求与已有状态"  # The seed's next step: a stopped task's card does not say it (app/turns/recovery_cards.py).
UNSET_PHASES = frozenset({START_PHASE, SEED_PHASE})
BLANK_PHASES = frozenset({"", *UNSET_PHASES})


def outcome_line(status: str) -> str:
    """The task card's status line once its run ended, by the same status as the answer's title."""
    return OUTCOME_LINES.get(status, OUTCOME_LINES["done"])


def answer_head(status: str) -> str:
    """How a turn that ended with ``status`` reads atop its answer card in a 话题区's thread: its status line's word
    (有结果, 停住了, 已停止, 等你)."""
    return outcome_line("failed" if status == "interrupted" else status)


# A Markdown code fence's own line (```, ```PLAIN_TEXT, ~~~python): no words of the request, only around them.
_FENCE = re.compile(r"(`{3,}|~{3,})[\w+.\- ]*")
_FONT_TAG = re.compile(r"</?font(?:\s[^>]*)?>", re.I)
_BOLD_WRAP = re.compile(r"\*\*([^*\n]+)\*\*")
_UPGRADE_PLACEHOLDER = re.compile(r"请升级至最新版本客户端[，,]?\s*以查看内容[。.]?")
_HR_LINE = re.compile(r"[-*_]{3,}")
_WRAP_PREFIXES = ("【用户编辑了刚才的消息】", "【用户撤回了刚才那条补充】", "用户对当前提问的反馈")
# A turn the Bridge started opens with its head: [Bridge 唤醒] a project lead's wake-up (app/project/project_loop.py WAKE_TEXT,
# OWNER_START_TEXT), [Bridge 叫醒] a revisit or a 长命令's end (app/panels/revisits.py, app/panels/bg_commands.py). What follows
# is the Agent's orders, not words for the owner: a stopped wake-up's card once read "[Bridge 唤醒] 收件箱有新回执，用户这…".
BRIDGE_HEAD = re.compile(r"\s*\[Bridge (唤醒|叫醒)\]\s*")
# How such a turn reads as a title, by the words its first line begins with after the head; a title ending in a colon
# takes the rest of that line (what the revisit looks at). Any other is its first clause (``bridge_title``).
BRIDGE_TITLES = (
    ("用户刚建了这个专项", "安排专项开工"),
    ("到了上一轮约定的回看时间，要看的是：", "到点回来看："),
    ("你约的条件满足了，提前回来看：", "回看条件满足了："),
    ("你约的条件检查出错，已经停了，提前叫醒你：", "回看条件检查出错："),
    ("这个话题起的长命令有结束的了", "长命令有结束的了"),
    ("这个话题起的长命令已超时未结束", "长命令超时还没结束"),
)
BRIDGE_DEFAULTS = {"唤醒": "收件箱有新回执", "叫醒": "到点回来看"}  # By the head, when nothing follows it.
_CLAUSE_END = re.compile(r"[，。；：,;:]")


def bridge_title(text) -> str:
    """The title of a turn the Bridge started (``text`` opens with BRIDGE_HEAD), in the owner's words (BRIDGE_TITLES, else
    the first clause after the head: 收件箱有新回执); '' for any other text. Never the head nor the orders after it."""
    first = next((line for line in str(text or "").splitlines() if line.strip()), "")
    head = BRIDGE_HEAD.match(first)
    if head is None:
        return ""
    rest = first[head.end():].strip()
    for begins, title in BRIDGE_TITLES:
        if rest.startswith(begins):
            tail = rest[len(begins):].strip() if title.endswith("：") else ""
            return title + tail if tail else title.rstrip("：")
    return _CLAUSE_END.split(rest, maxsplit=1)[0].strip() or BRIDGE_DEFAULTS[head.group(1)]


def request_line(text):
    """The round's request in one line: its first line that says something, not a heading the Bridge or a form put
    before the words ("用户补充回答：", a line ending in a colon of a few characters), not an edit/recall wrapper or
    Feishu card downgrade placeholder, nor a code fence's own line (a message pasted inside ```PLAIN_TEXT read
    "```PLAIN_TEXT" as a topic's title; the words inside the fence are the request). A turn the Bridge started reads as
    what it is about (``bridge_title``), never its orders."""
    title = bridge_title(text)
    if title:
        return title
    fallback = ""
    for raw in str(text or "").split("\n"):
        line = _FONT_TAG.sub("", raw).replace("\u2060", "").replace("\u200b", "").replace("\ufeff", "").replace("\u00a0", " ").strip()
        while line.startswith(">"):
            line = line[1:].strip()
        line = _BOLD_WRAP.sub(r"\1", line).strip()
        if not line or _FENCE.fullmatch(line) or _HR_LINE.fullmatch(line) or _UPGRADE_PLACEHOLDER.fullmatch(line):
            continue
        if line.endswith(("：", ":")) and len(line) <= 12:
            continue
        if line.startswith(_WRAP_PREFIXES):
            if line.endswith(("：", ":")):
                continue
            if not fallback:
                fallback = line
            continue
        if line.startswith("附件："):
            if not fallback:
                fallback = line
            continue
        return line
    return fallback


def wait_words(seconds) -> str:
    """How long, as the 看板's grey line says it (docs/ui.md 7: whole minutes, a space before the unit): "不到 1 分钟",
    "45 分钟", "2 小时 5 分钟", "3 天 2 小时"."""
    minutes = max(0, int(seconds)) // 60
    if minutes < 1:
        return "不到 1 分钟"
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时" + (f" {minutes} 分钟" if minutes else "")
    days, hours = divmod(hours, 24)
    return f"{days} 天" + (f" {hours} 小时" if hours else "")


# Who stopped a cancelled turn that is not the owner's own (core/jobs.py STOP_SOURCES; core/look.py OWNER_STOPS), as
# the 看板's line of it says it (``stopped_by``): 已停止 for the lead's (core/look.py CHOSEN_STOPS), 停住了 for the others.
STOPPED_BY = {"lead": "负责人停下了它", "guard": "专项停住了，一起停下了它", "proxy": "代答换了一批，停下了它"}
# The record's status line of a turn someone stopped, by who (``cancel_requested_by``, core/jobs.py STOP_SOURCES): the owner's
# own (any other source) reads 你停下了这一轮.
STOP_LINES = {"lead": "负责人停下了这一轮", "guard": "专项停住了，一起停下了这一轮", "proxy": "代答换了一批，停下了这一轮",
              "member": "群里有人停下了这一轮"}
# A failed turn whose saved reply reached its topic all the same (core/recovery.py saved_delivery, ``delivery_ok``): its run
# did not end cleanly after the reply, which is there to read (core/failure.py says no failure of it).
SENT_UNFINISHED = "这一轮没正常收尾，已保存的回复已送到话题"


def why_said(why) -> str:
    """"：<why>" of a stop's reason (core/jobs.py ``cancel_why``: what the lead or the butler said when it stopped the
    topic), on one line; '' without one."""
    why = " ".join(str(why or "").split()).rstrip("。")
    return f"：{why}" if why else ""


def stop_line(by, why="") -> str:
    """The status line of a turn stopped by ``by`` (STOP_LINES), with why it was stopped when the stop said (``why_said``)."""
    return STOP_LINES.get(str(by or ""), "你停下了这一轮") + why_said(why)


def stopped_by(record) -> str:
    """Who stopped the cancelled job ``record`` and why, as the 看板 and the top level's relay say it (STOPPED_BY, "被停止了"
    for the owner's own or a stop no one named; its ``cancel_why`` after it)."""
    return (STOPPED_BY.get(str(record.get("cancel_requested_by") or ""), "被停止了")
            + why_said(record.get("cancel_why")))
# The 看板's button that opens a topic's task card, where 检查并继续 and 看看 are (cards/board.py).
TASK_CARD_ACT = "去任务卡"


def span_words(seconds) -> str:
    """A length of time as the device lines say it: "2 分 10 秒", "5 秒", "3 小时 5 分"."""
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        hours, rest = divmod(seconds, 3600)
        return f"{hours} 小时" + (f" {rest // 60} 分" if rest // 60 else "")
    if seconds >= 60:
        minutes, rest = divmod(seconds, 60)
        return f"{minutes} 分" + (f" {rest} 秒" if rest else "")
    return f"{seconds} 秒"


def limit_words(seconds) -> str:
    """A patience as the card names it: "15 分钟", "6 小时" (whole units), else ``span_words``."""
    seconds = int(seconds)
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{seconds // 3600} 小时"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return span_words(seconds)


def device_name(device) -> str:
    """The device's name on a card: its alias (the same word the workspace carries, ``gpu1:/path``)."""
    return str((device or {}).get("alias") or "设备")


def device_status(device) -> str:
    """The status line of a turn whose device is not reachable now ("" while it is, or for a turn here): the link's
    ``details()``. A turn that waits for the user's answer says so and that the answer will be sent once it is back."""
    if not device or device.get("state") not in ("down", "connecting") or device.get("lost"):
        return ""
    name = device_name(device)
    if device.get("holding"):
        return f"{name} 连接中断。任务停在等你回答，连上后你的回答会送过去。"
    return f"{name} 连接中断，重连中（设备上照常在跑）· 已断 {span_words(device.get('down_seconds') or 0)}"


def device_over(device) -> str:
    """The line under a turn's status when the device's checkpoint grew past what the shim mirrors (1 MiB): the card's
    phase and steps come from the hub's copy, which is no longer the device's."""
    if not device or not device.get("checkpoint_over"):
        return ""
    return f"{device_name(device)} 上的检查点超过 1 MiB，没有同步到本机，上面的阶段和步骤可能不是最新的。"


def device_reconnected(device) -> str:
    """The execution trace's entry once the link is back."""
    return f"{device_name(device)} 已重新连上"


def device_unreachable(alias, why) -> str:
    """A turn that did not start because the device did not answer in time (nothing was queued, nothing ran here)."""
    return f"{alias} 连不上（{why}）。这一轮没有开始，也不会改到本机跑。"


def device_lost_notice(alias, seconds) -> str:
    """The recovery card's text for a turn whose device stayed away past the patience of ``seconds``."""
    after = f"超过 {limit_words(seconds)}" if seconds else "超过设定的耐心值"
    return f"{alias} 失联{after}，这一轮停住了；设备上的进程连上后会停掉。"


def device_stop_pending(alias) -> str:
    """The stop button was pressed while the device could not be reached."""
    return f"已请求停止，{alias} 连上后生效"


def device_restarted(alias) -> str:
    """The device lost the task (it restarted, or its supervisor was killed): the turn failed; the session is on the device."""
    return f"{alias} 重启过，这一轮停住了；会话还在设备上，点“检查并继续”会接着做。"


def device_hub_restarted(alias) -> str:
    """The turn's task process on the Bridge's machine went away under a turn on the device: the Bridge restarted, or only
    the task process was killed or exited. The record does not tell which (``interrupted_by`` is the same), so the words fit both."""
    return f"上一轮的任务进程断过（Covey 重启或任务进程退出），{alias} 上这一轮可能还在跑；点“检查并继续”会先停掉它再接着做。"


def device_interrupted(record) -> str:
    """What the recovery card of an interrupted turn on a device leads with ('' for a turn here): the device was lost past the
    patience (``interrupted_by`` device_lost), or the Bridge's machine or the task runner went away under it."""
    alias = str(record.get("device") or "")
    if not alias or record.get("status") != "interrupted":
        return ""
    if record.get("interrupted_by") == "device_lost":
        state = record.get("device_state")
        return device_lost_notice(alias, state.get("limit_seconds") if isinstance(state, dict) else 0)
    return device_hub_restarted(alias)


def retry_hint():
    """Where a task is tried again: its topic's task card (slash commands are retired)."""
    return '到这个话题的任务卡上点“检查并继续”'


def interrupted_notice(job_id) -> str:
    """The notice of task #``job_id`` left unfinished (a restart, its task runner gone): report_unfinished's text."""
    return f"任务 #{job_id} 停住了：中途被打断，没有跑完。{retry_hint()}，我会先核对做过的再接着做。"


def ask_words(record, listed=0) -> str:
    """What a question record (app/questions/questions.py) asks, in a line: its one question (or its header), else "3 个问题";
    with ``listed``, "3 个问题：" and each question cut to that many characters (the butler's topic_read)."""
    asked = [q for q in record.get("questions") or [] if isinstance(q, dict)]
    if len(asked) == 1:
        return str(asked[0].get("question") or asked[0].get("header") or "")
    if not asked:
        return ""
    if not listed:
        return f"{len(asked)} 个问题"
    return f"{len(asked)} 个问题：" + "；".join(str(q.get("question") or "")[:listed] for q in asked)


# A reply that promises to come back: nothing wakes the butler after its turn (app/prompts.py AREA_OPENING), so only a
# topic it opened or handed the matter to brings anything back. 等下载、等下单 are not 等下.
DEFERS = re.compile(r"稍后|等一?下(?![载单面])|待会儿?|一会儿|过会儿|回头(?:再|我|给你)|晚点|晚些时候"
                    r"|我(?:这就|马上)?(?:去|先去|再去)(?:查|看|找|问|试|确认|处理)|我先(?:查|看|找|问|试)(?:一下|看|查)")
TOPIC_NAMED = re.compile(r"(?<![A-Za-z0-9_])T\d{1,6}(?!\d)")
UNFOLLOWED = "（这件事没有交给话题，这一轮结束后不会有人接着做；要做就再说一句。）"


def defers(text) -> bool:
    """Whether a butler reply puts something off for later (DEFERS) without naming a topic (a T number) that would bring
    it back."""
    text = str(text or "")
    return bool(DEFERS.search(text)) and not TOPIC_NAMED.search(text)


# A topic's reply that leaves a choice to the owner in its words alone: "有一处口径需要你定一下……定下来我就改",
# "三期做不做、先做哪样，你定了我再开工", "要不要对齐，等你定。", "直接告诉我选哪套". The turn wrote no question, so it
# ended 任务完成 with no card and nothing 等你 on the board, and the choice was missed. Read in the reply's last two
# paragraphs, outside code, quotes and brackets (a card's own words 「要你定」 are not asked); not one with nothing to
# decide (没有要你定的事; 等你定的 R11 is a list's), nor one it will ask later (回来再请你定, 通过后再发确认卡请你拍板: what
# comes before it in its sentence says so).
LEFT_TO_OWNER = re.compile(
    r"(?:需要|要|得|请|等)(?:你|您)来?(?:定|选|挑|拍板|决定|定夺)(?![的时])"
    r"|(?:你|您)(?:定|选|挑|决定|拍板|确认)(?:了|好|下来)(?:之?后)?[，,]?(?:我|再|就)"
    r"|定下来(?:我|再|就)"
    r"|(?:你|您|告诉我|回我?一句)看?选哪"
    r"|(?:你|您)定[。.]?$")
NOTHING_LEFT = re.compile(r"没有|无|不用|不需要|不必|不再")
_WAIT_PREFIX = (
    r"(?:如果|若|要是|我们|这边|这里|目前|现在|暂时|暂且|还是|还得|只能|需要|可以|建议|后续|之后|后面|那就|还|先|再|我|要|得|会|那|就)"
)
# Anchor waiting introducers to clause start (or "的话") so a noun ending in "要/会/得" ("摘要等") never triggers.
_WAIT_INTRO = rf"(?:(?:^|[，,]\s*){_WAIT_PREFIX}{{0,2}}|的话)"
# Future waiting "等…" only: excludes enumeration ("日志、配置等"), homonyms ("等于/等级"), and completed waits ("等了/等到了").
_WAIT_DENG = (
    rf"{_WAIT_INTRO}(?:等待|等到|等候|等(?![待到候]))"
    r"(?![于级价同效额比差式号分距量长宽高重了过完好、，,。！？!?])"
)
ASKED_LATER_CLAUSE = re.compile(
    r"再|回来|之后|以后|到时|稍后|晚点|会先|(?:完|好|通过|出来|结果|结束|跑通|收尾)后|后[，,我]"
    rf"|{_WAIT_DENG}[^，,。！？!?]{{1,16}}(?:后|完|好|通过|出来|结果|数据|结论|报告|结束|跑通|了)"
    r"|(?<![已刚])(?:写|做|跑|改|测)完(?!了|毕|成)")
ASKED_LATER_PRIOR = re.compile(
    r"回来|之后|以后|到时|稍后|晚点|会先|出结果后|(?:完|好|通过|出来|结果|结束|跑通|收尾)后|后[，,我]"
    rf"|{_WAIT_DENG}[^，,。！？!?]{{0,16}}(?:完|好|通过|出来|结果|数据|结论|报告|结束|跑通|后|了)")
PRIOR_DONE = re.compile(
    r"(?:已|已经|刚|刚刚|都)[^，,。！？!?]{0,12}(?:完|好|过|合入|上线|提交|部署)"
    r"|(?:^|[，,]\s*)(?:我|我们|这边|终于|刚刚?|已经?){0,2}等到[^，,。！？!?]{0,10}了(?=$|[，,])")
PRIOR_PENDING = re.compile(rf"{_WAIT_DENG}|会先|先|稍后|回来|到时")
NOW_ASK = re.compile(r"现在|目前|此刻|当前|眼下")
PAST_DECISION_BEFORE = re.compile(
    r"上次|之前|先前|此前|刚才|刚刚|昨天|前天|上周|上轮|上一轮|前面|已经|早已|当时|原本|本来|按[你您]|照[你您]|根据[你您]")
PAST_DECISION_AFTER = re.compile(
    r"已经(?:定|选|拍板|确认|决定|同意|采纳|完成|落地|上线|合入|改完|改好|提交|部署|处理|推)"
    r"|已(?:定|选|拍板|确认|决定|同意|采纳|完成|落地|上线|合入|改完|改好|提交|部署|处理|推)"
    r"|当时就|刚才就")
_PAST_VERB = (
    r"(?:改|写|修|做|跑|推|发|合|提|删|补|换|清|升|切|上|下|落|处|执|完|部|署|并|建|开|关|停|启|加|减|放|留|存|记|配|调|测|验|审|重|回|更|迁|移|采|拆|导)"
    r"(?:完|好|掉|入|上|下去|上去|成|线|署|理|行|交|给|出|并|滚|启|动|复|置|证|过|布|送|级|新|改|除|移|纳|用|通|全)?"
)
PAST_ACTION_AFTER = re.compile(rf"{_PAST_VERB}(?:了(?!的)|[^，,。！？!?]{{1,12}}了[。.]?$)")
FUTURE_FOLLOWUP_START = re.compile(
    r"^(?:不用|不必|不要|不再|不用再|不(?![久少错同])|马上|立刻|接着|再|开始|去|会|能|可以|要)")
COMMA = re.compile(r"[，,]")
QUOTED = re.compile(r"「[^」\n]*」|“[^”\n]*”|`[^`\n]*`|\"[^\"\n]*\"|（[^）\n]*）|\([^)\n]*\)")
FENCED = re.compile(r"```.*?(?:```|$)|~~~.*?(?:~~~|$)", re.S)
SENTENCE_END = re.compile(r"[。！？!?；;]")
LIST_MARK = re.compile(r"^(?:[-*+>]\s+|\d+[.、)]\s*)+")
HEADING = re.compile(r"^#+\s*|^\*\*[^*]+\*\*[:：]?$|[:：]\**$")  # A line that only leads into what follows it.
ASK_CHARS = 300  # Of the words the question card takes.


def _is_deferred_or_past(plain, start, found) -> bool:
    before = plain[start:found.start()]
    comma_at = max((m.end() for m in COMMA.finditer(before)), default=0)
    earlier, clause = before[:comma_at].rstrip("，, "), before[comma_at:]
    if NOTHING_LEFT.search(clause[-6:]) or ASKED_LATER_CLAUSE.search(clause):
        return True
    if earlier and ASKED_LATER_PRIOR.search(earlier):
        completed = (
            bool(PRIOR_DONE.search(earlier))
            or ((earlier.endswith("了") or bool(NOW_ASK.search(clause))) and not PRIOR_PENDING.search(earlier))
        )
        if not completed:
            return True
    if PAST_DECISION_BEFORE.search(clause):
        return True
    end_match = SENTENCE_END.search(plain, found.end())
    after = plain[found.end():end_match.end() if end_match else len(plain)]
    if PAST_DECISION_AFTER.search(after):
        return True
    if found.group().endswith(("我", "就", "再")):
        rest = after.lstrip("，, 就我再")
        first_clause = COMMA.split(rest, 1)[0]
        if first_clause and not FUTURE_FOLLOWUP_START.match(first_clause) and PAST_ACTION_AFTER.search(first_clause):
            return True
    return False


def left_to_owner(text) -> str:
    """The words of a reply that leave a choice to the owner (LEFT_TO_OWNER), read from its end in its last two
    paragraphs: the line that asks, its list mark taken off, with the lines after it when it only leads into them (a
    heading, a line ending in a colon); cut to ASK_CHARS from the sentence that asks, an ellipsis where cut. '' when
    none does."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", FENCED.sub("\n\n", str(text or ""))) if p.strip()][-2:]
    for at in range(len(paragraphs) - 1, -1, -1):
        lines = paragraphs[at].splitlines()
        for index in range(len(lines) - 1, -1, -1):
            line = LIST_MARK.sub("", lines[index].strip())
            plain = QUOTED.sub(lambda m: "　" * len(m.group()), line)  # Same length: offsets stay the line's.
            for found in LEFT_TO_OWNER.finditer(plain):
                start = max((m.end() for m in SENTENCE_END.finditer(plain, 0, found.start())), default=0)
                if _is_deferred_or_past(plain, start, found):
                    continue
                if HEADING.search(line):
                    rest = lines[index + 1:] or (paragraphs[at + 1].splitlines() if at + 1 < len(paragraphs) else [])
                    line = "\n".join([line, *(r.strip() for r in rest)])
                if len(line) <= ASK_CHARS:
                    return line
                cut = line[start:start + ASK_CHARS]
                return ("…" if start else "") + cut + ("…" if start + ASK_CHARS < len(line) else "")
    return ""


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_WANT_ENGLISH_RE = re.compile(r"用英文|写英文|英文版|翻译成英|in\s+english|english\s+version|write\s+in\s+english", re.I)
_DRIFT_STRIP_RE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]+`|!?\[[^\]]*\]\([^)]*\)|https?://\S+", re.S)
ENGLISH_DRIFT_NOTE = "（提示：这一轮提问是中文，但上面回复基本为英文；需要中文版的话直接说一句就行。）"


def english_drift(request, reply) -> bool:
    """Whether a Chinese request got an almost all-English prose reply (code, links and URLs excluded)."""
    req, rep = str(request or ""), str(reply or "")
    if len(_CJK_RE.findall(req)) < 2 or _WANT_ENGLISH_RE.search(req):
        return False
    prose = "".join(_DRIFT_STRIP_RE.sub(" ", rep).split())
    if len(prose) < 200:
        return False
    cjk = len(_CJK_RE.findall(prose))
    latin = len(_ASCII_LETTER_RE.findall(prose))
    return (cjk / len(prose)) < 0.15 and (latin / len(prose)) > 0.50
