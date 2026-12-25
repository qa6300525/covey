"""The Bridge tools the butler's session gets (docs/butler.md): name, the description the model reads
(Chinese, like the owner's other tool notes) and the arguments' JSON schema. The MCP server lists these
(tools/list); the Bridge's handlers take the same arguments (app/butler_tools.py, app/butler_search.py,
app/butler_topics.py, app/butler_panel.py). Standard library only.

Every handler answers {"ok": bool, "text": what the model reads, "data": {...}}; a topic is named by its number
("T12", "412") or its topic id.
"""
from __future__ import annotations

from covey.core import env as cenv, lanes
from covey.core import topic_first, web_sync
from covey.core.text import ZI_RULE

ASK_SHORT = "部署、删除、花钱、对外发送、占机器"
ASK_NOTE = "什么时候问主人话题自己知道，不用写“严禁发问题卡”“别问我”"
TOPIC = {"type": "string", "description": "话题：T 号（如 T412）或 topic_id"}
TASK = ("交给话题的任务说明：做什么、范围、约束，用主人的说法；不含路由用语（开话题、放到哪个 T 号、转给谁）和本机路径。"
        "主人原话和附件由 Bridge 附上。" + ASK_NOTE)
ATTACHMENTS = {"description": "可选，主人这条消息的附件交给它哪些：all 全部（默认）、none 不给、或序号列表（如 [\"图片 1\", \"文件 2\"]，"
                              "或按附件块里的先后写 [1, 3]）。这一轮里主人又补充了消息时，补充的附件接在后面连着数"
                              "（第一条有图片 1，补充里的图片 1 就是图片 2）；填了 message 时默认给那条的。一条消息拆成几件事时，用它把附件分给对应的话题",
               "anyOf": [{"type": "string", "enum": ["all", "none"]},
                         {"type": "array", "items": {"anyOf": [{"type": "integer", "minimum": 1}, {"type": "string"}]}}]}
MESSAGE = {"type": "integer", "minimum": 1,
           "description": "可选，这件事出自主人这一轮第几条消息（开头那条是 1，补充的接着数）：只带那条的原话，话题挂在那条下面。"
                          "一轮里几条消息说的是不同的事时填"}
MESSAGE_SHORT = {"type": "integer", "minimum": 1, "description": "可选，同 topic_start 的 message"}
LEAD_ATTACHMENTS = {"type": "array", "items": {"type": "string"}, "description": "可选，转给它的附件，如[\"图片 1\"]或[\"all\"]；不写不转"}
SEND_ATTACHMENTS = {"type": "array", "items": {"type": "string"},
                    "description": "可选，主人的附件给负责人哪些，如[\"图片 1\"]或[\"none\"]；不写全给（填了 message 给那条的）"}
HARNESS_ARG = ("主人点名用哪个 Harness 时必须填（如“用 Claude Code”“让 Codex 做”），值写 Harness 名：claude、codex 等；"
               "主人没点名就不填，用设置里的默认")
MODEL_ARG = "主人点名用哪个模型时必须填，写模型名；主人没点名就不填，用设置里的默认"
EFFORT_ARG = "主人点名思考预算时必须填（如“用高预算”“max”）；主人没点名就不填，用设置里的默认"
REDACTION_ARG = {"type": "boolean",
                 "description": "这个话题脱不脱敏，不填用设置里新话题的默认。新话题默认脱敏、所选 Harness 又不能脱敏时，"
                                "这次调用会被拒绝并写明原因：先问主人，主人明确同意这个话题不脱敏后，才带 false 再调一次"}
DONE = "结论由 Bridge 发给主人，你不用等、也不用转述。"
CRITERIA = {"type": "array", "maxItems": 4, "items": {"type": "string"},
            "description": "可选，做完的标准，1 到 4 条，每条一句话：主人说的，或这件事做完必须满足的（如“全量测试通过”"
                           "“合进 main 并推送”）。话题每轮结束逐条核对，没满足的显示在答案卡上。问答、查询、调研不写"}
CRITERIA_CHANGE = {"type": "array", "maxItems": 4, "items": {"type": "string"},
                   "description": "可选，主人要改这个话题的完成标准时给出新的 1 到 4 条（给空数组就去掉）；不改不填"}

TOOLS = (
    {"name": "topics_list",
     "description": "列出主人私聊里的话题：等你 / 有结果没看 / 在做 / 最近的，每行是 T 号、标题、所在组、工作区、Harness、"
                    "在问什么或最后一句、更新时间。问进度、找相关话题、决定要不要转交时先用它；每条消息开头的快照已经有概况。",
     "input_schema": {"type": "object", "properties": {
         "group": {"type": "string", "enum": ["waiting", "result", "running", "recent", "all"],
                   "description": "waiting 等你，result 有结果没看（和看板同一口径：停住的、停止的也算，没看过的不论多久都在），"
                                  "running 在做，recent 最近 3 天动过的（默认），all 全部"},
         "query": {"type": "string", "description": "按 T 号、标题（首条消息的第一行）、工作区过滤；"
                                                    "按链接、路径、内容找是哪个话题做的，用 topics_search"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 60, "description": "最多几行，默认 20"}}}},
    {"name": "topics_search",
     "description": "按线索找是哪个话题的哪一轮做的：飞书文档链接或 token、文件路径、关键词，一次 1 到 5 条。"
                    "搜主人私聊里所有话题的每一轮（主人的话、结果、检查点的产物和做完的步骤等），不只标题和首条消息。"
                    "每条命中是 T 号 · #轮次 · 时间 · 怎么出现的（第一次出现：之前的轮次都没有，多半是这一轮做的；"
                    "结果里也有：主人给过或之前出现过，这一轮的结果里也有；只是提到：只在主人的话里）· 片段。"
                    "主人说“之前话题给的文档/文件/结果”时先用它，链接和路径比关键词准；wiki 链接没命中时，"
                    "先查出它对应的 docx token 再搜，或读文档取标题里的词再搜。两个以上话题都像时问主人。",
     "input_schema": {"type": "object", "required": ["clues"], "properties": {
         "clues": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string"},
                   "description": "线索：飞书链接（取其中的 token）、token、文件路径、关键词"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 30, "description": "最多列几轮，默认 10"}}}},
    {"name": "topic_read",
     "description": "读一个话题最近几轮：主人的问题、结论（结果的开头）、检查点（阶段、做完的步骤、产物、下一步、在等主人什么、"
                    "每一步的状态和开始、做完的时间与用时、提交/部署/自检），"
                    "以及没回答的问题和选项。给 job 读指定的那一轮（如 topics_search 找到的），结果给得更长。"
                    "回答进度问题或替主人答题前用它；不要去读话题的原始记录文件。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC,
         "job": {"type": "string", "description": "可选，轮次编号（如 2906 或 #2906）：读这一轮，turns 是到它为止的几轮"},
         "turns": {"type": "integer", "minimum": 1, "maximum": 5,
                   "description": "几轮，默认最近 2 轮；给了 job 时默认 1"}}}},
    {"name": "workspaces_list",
     "description": "列出可用的工作区：名字、路径、主人写的一行用途、最近在这里开的话题。开话题前用它选工作区。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "models_health",
     "description": "查看当前已启用 Harness 的可选模型及实时可用性状态（可用 / 冷却中 / 地区不支持 / 重试中 / 待复测 / 未测）。"
                    "开话题前想确认哪些模型可用、或主人问哪些模型通不通时用它。"
                    "默认只读不消耗额度；传 probe: true 可对指定模型（或当前默认与优先备选模型，最多 6 个）发一次轻量探活并立刻更新状态。",
     "input_schema": {"type": "object", "properties": {
         "harness": {"type": "string", "description": "可选：只查看某个 Harness（如 codex、agy、claude）"},
         "models": {"type": "array", "maxItems": 8, "items": {"type": "string"},
                    "description": "可选：指定要查看或探活的模型（可写 harness:model 或模型 id）"},
         "probe": {"type": "boolean", "description": "true：发起轻量真实探活并写回健康状态；false（默认）：只读当前状态"}}}},
    {"name": "topic_start",
     "description": "为一件新的事开一个话题去做（可能超过一两分钟的、要改代码或文件的、主人说开话题的），而不是在自己这一轮里做；"
                    "只读、一两分钟能做完的查询和命令你自己做。话题挂在主人这条提问下面；和已有话题是同一件事时不要新开，用 topic_send。"
                    "一件独立的事一个话题；"
                    "prompt 是交给话题的任务说明：用主人的说法写清楚要做什么、范围和主人提的约束（路径、别做什么、怎么交付），"
                    "可以补指代的是哪个话题、之前定过什么（最多 200 字，只写对话里的事实）。不要写“开个话题”“单开一个”"
                    "“放到 T 号里”这类路由的话，不要写对你说的话，不要抄附件的本机路径；不加你自己的计划和验收标准。"
                    "主人这条消息的原文和附件 Bridge 会自动附在后面。话题一律直接开工"
                    "（运行方式是独立 worktree 的除外：它在话题里出一张预填好的启动卡，等主人点开始）。马上返回，不要等它做完：进展会出现在之后消息的快照里。"
                    + DONE,
     "input_schema": {"type": "object", "required": ["title", "prompt", "workspace", "user_requested", "why"],
                      "properties": {
         "title": {"type": "string", "description": "话题的标题，说是哪件事：中文、中文标点（：，不用半角 : ,），20 字以内"},
         "prompt": {"type": "string", "description": TASK},
         "attachments": ATTACHMENTS,
         "message": MESSAGE,
         "workspace": {"type": "string", "description": "工作区名（workspaces_list 里的），不是任意路径"},
         "user_requested": {"type": "boolean", "description": "主人在最新这条消息里亲口要求做这件事（直接下令、“去做”“开个话题”）为 true；你自己推断的为 false"},
         "why": {"type": "string", "description": "一行中文：为什么选这个工作区和配置"},
         "criteria": CRITERIA,
         "harness": {"type": "string", "description": HARNESS_ARG},
         "model": {"type": "string", "description": MODEL_ARG},
         "effort": {"type": "string", "description": EFFORT_ARG},
         "redaction": REDACTION_ARG,
         "request_id": {"type": "string",
                        "description": "可选：响应收件箱里哪条 lead_request（填其 leadreq-... 编号）；本轮有多条同目标或要求交回的协调请求时显式传入以精确绑定结果交回"},
         "council": {"type": "object",
                     "description": "可选：主人在私聊要求开多模型讨论室时填（如 {\"preset\":\"debate\"} 或 {\"preset\":\"quick\"}）。"
                                    "Bridge 建完新话题后会直接在该话题原地拉起原生讨论室，不再让新话题主模型先空跑一轮；models 可省略由 Bridge 自动挑选健康异构模型",
                     "properties": {
                         "preset": {"type": "string", "enum": ["quick", "debate", "deep"]},
                         "prompt": {"type": "string"},
                         "models": {"type": "array", "items": {"type": "string"}},
                         "focus_points": {"type": "array", "items": {"type": "string"}},
                         "decide_policy": {"type": "string", "enum": ["always", "on_consensus", "never"]},
                     }}}}},
    {"name": "topic_send",
     "description": "把主人的话追加给一个已有话题（同一件事，几天前的也算）：它正在跑就作为补充，已经停了就开它的下一轮。"
                    "text 写这次交给它的内容：主人要它补做或改的事，用主人的说法，去掉“接着放到 T 号里”“转给那个话题”这类路由的话"
                    "和本机路径；主人原话和附件 Bridge 会附上。交给哪个由你判断，但要有把握（主人提了 T 号、在说刚才那件事、"
                    "只有一个话题对得上）；两个以上都像时先用 AskUserQuestion 问主人。在回复里写明交给了哪个话题。" + DONE,
     "input_schema": {"type": "object", "required": ["topic", "text"], "properties": {
         "topic": TOPIC,
         "text": {"type": "string", "description": "交给话题的内容：主人这次要它做或补充的事，不含路由用语和本机路径"},
         "note": {"type": "string", "description": "可选，一句背景（最多 100 字）：写在你卡上“转给”那一行，也交给话题的模型；"
                                                   "不写路径，不写给主人看的话"},
         "title": {"type": "string", "description": "可选，开下一轮时任务卡上的标题，中文，20 字以内；不填用话题原来的标题"},
         "criteria": CRITERIA_CHANGE,
         "attachments": ATTACHMENTS,
         "message": MESSAGE_SHORT}}},
    {"name": "topic_fork",
     "description": "从一个已有话题分叉出新话题：新话题带着原话题的背景，原话题不受影响。相关但不是同一件事、又需要原话题的上下文时用。",
     "input_schema": {"type": "object", "required": ["topic", "title", "prompt"], "properties": {
         "topic": TOPIC, "title": {"type": "string", "description": "新话题的标题，说是哪件事：中文、中文标点，20 字以内"},
         "prompt": {"type": "string", "description": TASK},
         "attachments": ATTACHMENTS,
         "message": MESSAGE_SHORT}}},
    {"name": "question_answer",
     "description": "主人说了怎么答某个话题的选择题时（如“T412 选 A”），替他答掉。只认选择题：每题都要答，选项必须是列表里的原文，"
                    "多选给列表；自由文字的回答不行，改用 topic_send 作为补充。答完告诉主人答了什么。",
     "input_schema": {"type": "object", "required": ["topic", "answers"], "properties": {
         "topic": TOPIC,
         "answers": {"type": "object", "description": "题目 id（或题目原文）→ 选项原文；多选的给数组",
                     "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}}},
    {"name": "topic_priority",
     "description": "主人说某个话题急时，把它在看板里本组内提到最前（不打乱“等你 → 在做 → 有结果”的先后）。"
                    "主人说某个话题不用管了时，给 remove: true，把它从看板和快照里撤下；话题本身不动，它有新问题或新结果时会自己回来。",
     "input_schema": {"type": "object", "required": ["topic"], "properties": {
         "topic": TOPIC, "remove": {"type": "boolean", "description": "true：从看板撤下，而不是提前"}}}},
    {"name": "principle_save",
     "description": "记下主人说的一条长期适用的原则或偏好（“以后……”“原则是……”“记住……”“都要……”），之后每个话题和你自己的每一轮"
                    "都会看到它，主人不用再重说。一次性的要求（只对这件事、这一轮）不记。scope 选 owner 是通用的、所有工作区都适用；"
                    "只对某个工作区（仓库、项目）成立的选 workspace 并写工作区名。text 用主人的说法概括成一句，最多 200 字，"
                    "不写令牌、密码这类机密。同一组里已有意思相同的会返回已有的 id，不重复记。记下后在回复里说一句“已记下：……”。",
     "input_schema": {"type": "object", "required": ["scope", "text"], "properties": {
         "scope": {"type": "string", "enum": ["owner", "workspace"],
                   "description": "owner：通用，所有话题都看到；workspace：只有这个工作区里的话题看到（你自己在这个工作区时也看到）"},
         "workspace": {"type": "string", "description": "scope 为 workspace 时必填：工作区名（workspaces_list 里的）"},
         "text": {"type": "string", "description": "原则本身，一句话，最多 200 字"}}}},
    {"name": "principle_delete",
     "description": "主人说“忘掉/删掉那条原则”“以后不用……了”时，删掉记下的那条原则。先用 principles_list 找到它的 id；"
                    "对不上是哪条时问主人。删完在回复里说删了哪条。",
     "input_schema": {"type": "object", "required": ["id"], "properties": {
         "id": {"type": "string", "description": "原则的 id（principles_list 每行开头的，如 p1a2b3c）"}}}},
    {"name": "principles_list",
     "description": "列出记下的主人的原则：每行是 id · 通用或工作区名 · 记下的日期 · 正文。主人问记了哪些原则、要删某条、"
                    "或你要确认某条有没有记过时用。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "settings_panel",
     "description": "主人要看或改管家的设置时，在私聊里发出设置卡；设置只能由主人在卡上改，你不能改。",
     "input_schema": {"type": "object", "properties": {}}},
)

NAMES = tuple(tool["name"] for tool in TOOLS)

KNOWLEDGE_ENV = "COVEY_KNOWLEDGE"
HISTORY_ENV = "COVEY_HISTORY_CMD"
ENTRY_ID = {"type": "string", "description": "条目的 id（knowledge_search 每行开头的，如 k1a2b3c）"}
KNOWLEDGE_TOOLS = (
    {"name": "knowledge_save",
     "description": "记一条知识条目：主人说“记一下……”“记下来”时用。只记主人说的，不要自己总结着记；说“把 T483 的结论记一下”时，"
                    "先用 topic_read 读那一轮再起草。text 用主人的说法概括成一句，最多 200 字，不写令牌、密码这类机密。"
                    "scope 选 owner 是通用的；只对某个工作区成立的选 workspace 并写工作区名。同一组里已有意思相同的会返回已有的 id，"
                    "不重复记。记完在回复里列出 id 和正文。",
     "input_schema": {"type": "object", "required": ["scope", "kind", "text"], "properties": {
         "scope": {"type": "string", "enum": ["owner", "workspace"],
                   "description": "owner：通用，所有话题都带上；workspace：只有这个工作区里的话题带上"},
         "workspace": {"type": "string", "description": "scope 为 workspace 时必填：工作区名（workspaces_list 里的）"},
         "kind": {"type": "string", "enum": ["decision", "practice", "pitfall", "fact", "question"],
                  "description": "decision 决定，practice 做法，pitfall 坑，fact 事实，question 待定"},
         "text": {"type": "string", "description": "条目本身，一句话，最多 200 字"},
         "why": {"type": "string", "description": "可选：为什么，最多 200 字"},
         "source_topic": {"type": "string", "description": "可选：这条来自哪个话题（T 号，如 T483）"}}}},
    {"name": "knowledge_update",
     "description": "主人说“改成……”时，改写一条知识条目：写一条新的取代旧的（新 id），旧的变成已取代、仍可在 knowledge_search 的 history 里查到。"
                    "先用 knowledge_search 找到 id；kind 和 why 不给就沿用原来的。",
     "input_schema": {"type": "object", "required": ["id", "text", "reason"], "properties": {
         "id": ENTRY_ID, "text": {"type": "string", "description": "改写后的正文，一句话，最多 200 字"},
         "kind": {"type": "string", "enum": ["decision", "practice", "pitfall", "fact", "question"]},
         "why": {"type": "string", "description": "改写后的原因；不给就沿用"},
         "reason": {"type": "string", "description": "为什么改（主人的说法）"}}}},
    {"name": "knowledge_drop",
     "description": "主人说“删了”“作废”时，把一条知识条目作废（记录留着，不再带进任何话题）。先用 knowledge_search 找到 id。",
     "input_schema": {"type": "object", "required": ["id", "reason"], "properties": {
         "id": ENTRY_ID, "reason": {"type": "string", "description": "为什么作废（主人的说法）"}}}},
    {"name": "knowledge_search",
     "description": "搜知识条目：query 用空格隔开几个词，命中的词越多越靠前；每行是 id · 组 · 类型 · 日期 · 正文 · 来源 T 号。"
                    "查以前做过的事、之前的决定时第一步用它；没找到再 topics_search（按链接、路径、关键词找话题）。",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "搜索词；留空列出最近的"},
         "workspace": {"type": "string", "description": "可选：只搜通用和这个工作区的"},
         "history": {"type": "boolean", "description": "true：也搜已被取代、已作废的"}}}},
)
HISTORY_TOOLS = (
    {"name": "history_search",
     "description": "搜 Claude、Codex 和 Bridge 的全部历史轮次（主人的一句请求加之后做的事）：问以前做过的事、之前的做法，"
                    "knowledge_search 和 topics_search 都没找到时用。query 写一句话描述；返回命中的轮次：时间、工作区、T 号、请求、"
                    "做了哪些步骤、结论开头和原文位置。最多等 70 秒；超时或没有这个命令会直接说。",
     "input_schema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "一句话描述要找的事"},
         "workspace": {"type": "string", "description": "可选：只查这个工作区"},
         "since": {"type": "string", "description": "可选：只查最近多久，如 30d（天数）"}}}},
)
PEER_TOOLS = (
    {"name": "peer_nodes",
     "description": "只读查询：列出已同步到网页工作台的其他机器/副节点（如 win-pc）及其最近同步时间。"
                    "要查看某台副节点上有哪些话题或先确认副节点机器名时用它；本工具仅只读查询，不能操作副节点。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "peer_topics",
     "description": "只读查询：按副节点机器名（如 win-pc）查该节点已同步的话题列表与状态摘要（含同步时间、T 号、状态、工作区、模型、最新摘要、待答问题）。"
                    "仅只读，不能向副节点发消息或停任务。",
     "input_schema": {"type": "object", "required": ["node"], "properties": {
         "node": {"type": "string", "description": "副节点机器名（如 win-pc；不确定时先调 peer_nodes）"},
         "query": {"type": "string", "description": "可选：按 T 号、标题、工作区或摘要关键词过滤"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "最多列多少个话题，默认 20，最多 50"}}}},
    {"name": "peer_topic_read",
     "description": "只读查询：查看指定副节点某个话题的最近几轮正文、状态与待答问题（附带同步时间与截断范围说明）。"
                    "仅只读，不能向副节点发消息、回答问题或停任务。",
     "input_schema": {"type": "object", "required": ["node", "topic"], "properties": {
         "node": {"type": "string", "description": "副节点机器名（如 win-pc）"},
         "topic": {"type": "string", "description": "该副节点的话题：T 号（如 T12）或话题 key"},
         "turns": {"type": "integer", "minimum": 1, "maximum": 10, "description": "读取最近几轮，默认 3，最多 10"}}}},
    {"name": "peer_search",
     "description": "只读查询：在指定副节点已同步的话题与轮次中按关键词搜索（返回命中片段、话题 T 号/key 与同步时间）。",
     "input_schema": {"type": "object", "required": ["node", "query"], "properties": {
         "node": {"type": "string", "description": "副节点机器名（如 win-pc）"},
         "query": {"type": "string", "description": "要搜索的关键词、文件名或 T 号"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 30, "description": "最多返回多少条命中，默认 10，最多 30"}}}},
)
PEER_NAMES = tuple(tool["name"] for tool in PEER_TOOLS)
ALL_NAMES = NAMES + tuple(tool["name"] for tool in KNOWLEDGE_TOOLS + HISTORY_TOOLS)


def peer_listed(environ=None) -> bool:
    """Whether the read-only peer-node query tools are listed (COVEY_WEB=1 with a primary web.json)."""
    return web_sync.primary_configured(environ)


BUTLER_RULES_ENV = "COVEY_BUTLER_RULES"
START_OWN = ("（可能超过一两分钟的、要改代码或文件的、主人说开话题的），而不是在自己这一轮里做；"
             "只读、一两分钟能做完的查询和命令你自己做。")
START_BUTLER = ("（要查一圈的、要跑命令的、要改代码或文件的、要联网或多步操作的、预计超过半分钟的、主人说开话题的），"
                "不要先自己试一试，派出去；只有几秒内就能答完的快答（不用工具，或一两次只读查询）才自己答，"
                "拿不准就派出去，主人明确说“你直接做”时例外。")
assert any(tool["name"] == "topic_start" and START_OWN in tool["description"] for tool in TOOLS)


def butler_tools(tools) -> tuple:
    """``tools`` with topic_start's description as the butler's rules say it (START_BUTLER in place of START_OWN)."""
    return tuple({**tool, "description": tool["description"].replace(START_OWN, START_BUTLER)}
                 if tool["name"] == "topic_start" else tool for tool in tools)


# 专项 (COVEY_PROJECTS=1, docs/architecture.md 专项): the tools of a project's lead (app/project_tools.py, app/project_lead.py).
LEAD_ENV = "COVEY_PROJECT_LEAD"
THREAD = {"type": "string", "description": "专项的话题：T 号（如 T412）或 topic_id，要是这个专项的话题"}
ASK_MAX = 4
PROJECT_ASK = {
    "name": "project_ask",
    "description": f"问主人要他定的事（{ASK_SHORT}，范围、取舍，或主人说过要自己定的）：这一轮结束时 Bridge 发问题卡、进“等你”，"
                   "任何汇报风格都发，主人答了会接着叫你。一次最多 4 题，你之前问了还没答的会并进来。",
    "input_schema": {"type": "object", "required": ["questions"], "properties": {
        "summary": {"type": "string", "description": "一句话：要主人定什么"},
        "questions": {"type": "array", "minItems": 1, "maxItems": ASK_MAX, "items": {
            "type": "object", "required": ["id", "question"], "properties": {
                "id": {"type": "string"},
                "header": {"type": "string"},
                "question": {"type": "string"},
                "context": {"type": "string"},
                "multiple": {"type": "boolean"},
                "options": {"type": "array", "items": {"type": "object", "required": ["label"], "properties": {
                    "label": {"type": "string"},
                    "description": {"type": "string"}}}}}}}}},
}
PROJECT_ASK_CLOSE = {
    "name": "project_ask_close",
    "description": "收起你用 project_ask 问过、主人还没在卡上答、但已经不用他再答的问题卡：主人已在私聊（管家转来的话）、网页或文档里定了，"
                   "或进展让它过时了。卡标为已收起、移出主人的“等你”；这不算主人的回答，也不算同意或授权，还要他定的用 project_ask 再问。"
                   "状态包列着你还在等答的卡和它们的 token。",
    "input_schema": {"type": "object", "required": ["reason"], "properties": {
        "token": {"type": "string", "description": "要收的那张卡的 token（状态包里有）；只有一张在等时可不填"},
        "reason": {"type": "string", "description": "一句话：为什么不用主人再答（最多 120 字，写在收起的卡上给主人看）"}}},
}

PROJECT_TOOLS = (
    {"name": "project_topic_start",
     "description": "为这个专项开一个话题去做一件事，马上返回，不要等它做完：话题结束后会有下一轮叫醒你。"
                    "prompt 是交给话题的任务说明：做什么、范围、主人提的约束、交付什么，用清楚的话写，不抄本机路径，不加你自己的计划之外的内容。"
                    "同时在做的话题不设上限；一件独立的事一个话题。workspace 可省略（自动继承本专项默认工作区），跨仓时用 workspaces_list 选。"
                    "话题一律直接开工。",
     "input_schema": {"type": "object", "required": ["title", "prompt", "why"], "properties": {
         "title": {"type": "string", "description": "话题的标题，说是哪件事：中文、中文标点，20 字以内"},
         "prompt": {"type": "string", "description": "交给话题的任务说明。" + ASK_NOTE},
         "workspace": {"type": "string", "description": "可选：工作区名（workspaces_list 里的），不填时自动继承专项默认工作区"},
         "base_ref": {"type": "string", "description": "可选：同仓并发自动创建独立 worktree 时的起点分支或提交（默认主干）"},
         "attachments": LEAD_ATTACHMENTS,
         "user_requested": {"type": "boolean", "description": "主人在这个专项里亲口要求做这件事为 true；你自己推断的为 false"},
         "why": {"type": "string", "description": "一行中文：为什么选这个工作区和配置"},
         "criteria": CRITERIA,
         "harness": {"type": "string", "description": HARNESS_ARG},
         "model": {"type": "string", "description": MODEL_ARG},
         "effort": {"type": "string", "description": EFFORT_ARG},
         "redaction": REDACTION_ARG,
         "request_id": {"type": "string",
                        "description": "可选：响应收件箱里哪条 lead_request（填其 leadreq-... 编号）；本轮有多条同目标或要求交回的协调请求时显式传入以精确绑定结果交回"},
         "council": {"type": "object",
                     "description": "可选：主人在私聊要求开多模型讨论室时填（如 {\"preset\":\"debate\"} 或 {\"preset\":\"quick\"}）。"
                                    "Bridge 建完新话题后会直接在该话题原地拉起原生讨论室，不再让新话题主模型先空跑一轮；models 可省略由 Bridge 自动挑选健康异构模型",
                     "properties": {
                         "preset": {"type": "string", "enum": ["quick", "debate", "deep"]},
                         "prompt": {"type": "string"},
                         "models": {"type": "array", "items": {"type": "string"}},
                         "focus_points": {"type": "array", "items": {"type": "string"}},
                         "decide_policy": {"type": "string", "enum": ["always", "on_consensus", "never"]},
                     }}}}},
    {"name": "project_topic_add",
     "description": "主人明确要求把私聊里还不在任何专项的普通话题收进这个专项时用（一次最多 10 个，收进时不打断它们正在跑的任务）。"
                    "只在主人在场直接对话（或补充）触发的这一轮，或唤醒轮带上主人明确要求收进的依据 evidence（msg:<消息 id> 或 ask:<问题 token>）时可用；"
                    "没有主人明确要求时不能自行顺手把外部普通话题收进来（只读参考请用 topic_read）。别的专项的话题、负责人话题、管家、代答话题以及被主人移出过专项的话题会拒绝。",
     "input_schema": {"type": "object", "required": ["threads"], "properties": {
         "threads": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string"},
                     "description": "要收进这个专项的已有普通话题：T 号（如 T147）或 topic_id，一个一项"},
         "why": {"type": "string", "description": "可选，一句话：主人为什么要求把它们收进专项（最多 100 字）"},
         "evidence": {"type": "string", "description": "唤醒轮调用时提供：主人明确要求收进的消息 msg:<消息 id> 或答复 ask:<问题 token>"}}}},
    {"name": "project_topic_send",
     "description": "给这个专项里的话题加话：它正在跑就作为补充，已经停了就开它的下一轮。text 写要它补做或改的事。"
                    "主人在专项里明确要求时（主人在场的这一轮，或填 evidence），thread 也可以是主人私聊里还不在任何专项的普通话题，它会先被收进这个专项再加话；"
                    "没有主人明确要求时不能自行收进专项外的话题（只读参考请用 topic_read），主人移出过的话题、别的专项的话题、负责人话题照旧拒绝。",
     "input_schema": {"type": "object", "required": ["thread", "text"], "properties": {
         "thread": {"type": "string",
                    "description": "目标话题：T 号（如 T412）或 topic_id；默认是这个专项的话题，主人明确要求时也可以是未入任何专项的普通话题"},
         "text": {"type": "string", "description": "交给话题的内容：要它做或补充的事"},
         "note": {"type": "string", "description": "可选，一句背景（最多 100 字）"},
         "evidence": {"type": "string",
                      "description": "唤醒轮把未入专项的普通话题收进并加话时提供：主人明确要求的消息 msg:<消息 id> 或答复 ask:<问题 token>"},
         "request_id": {"type": "string",
                        "description": "可选：响应收件箱里哪条 lead_request（填其 leadreq-... 编号）；本轮有多条同目标或要求交回的协调请求时显式传入以精确绑定结果交回"},
         "attachments": LEAD_ATTACHMENTS}}},
    {"name": "project_topic_stop",
     "description": "主人要停这个专项里的某个话题时用：停掉它排队和在跑的任务，也收掉它还在等主人回答的问题（话题不再等回答），"
                    "话题仍记在专项里、算结束。只能停这个专项自己的话题；停掉的话题要接着做，再用 project_topic_send 给它加话。"
                    "why 写主人为什么要停（可选，一句话）。",
     "input_schema": {"type": "object", "required": ["thread"], "properties": {
         "thread": THREAD, "why": {"type": "string", "description": "可选，一句话：主人为什么要停"}}}},
    {"name": "project_note",
     "description": "在专项卡上记一条进展（最多 600 字）。report 为 true 的才是要告诉主人的，按风格过滤（只在里程碑和完成、话题结束、"
                    "或详细时才发），照 Markdown 显示：第一行一句话写结论，细节另起行，几件事写成短列表（每项一行），"
                    "不挤成一段，不写标题和表格。kind：milestone 里程碑，thread 话题的结果，note 一般进展。要主人定的事用 project_ask。"
                    "decision 为 true 时也记进决定日志（之后每一轮都看到最近 10 条）。别每步都记。",
     "input_schema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": "最多 600 字（" + ZI_RULE + "）：第一行写结论，细节可以另起行、写成短列表"},
         "report": {"type": "boolean", "description": "要告诉主人为 true；默认 false，只放在卡上"},
         "kind": {"type": "string", "enum": ["milestone", "thread", "note"], "description": "默认 note"},
         "decision": {"type": "boolean", "description": "这是一条定下来的决定为 true"}}}},
    PROJECT_ASK,
    PROJECT_ASK_CLOSE,
    {"name": "project_goal",
     "description": "写下这个专项的目标和完成标准：给主人看的一两句（要做成什么、做到什么算完，最多 200 字），网页工作台的专项标题下就显示它。"
                    "第一轮还没写过时写一次即锁定；之后只有主人在这个专项里发来新要求或回答问题同意改目标时才能更新（需填 evidence），不可自行把目标改大或缩水。"
                    "遇到偏离当前目标的独立新目标，用 project_branch 分出新专项或用 project_ask 问主人。只写目标，不写进度、状态和派活的安排。",
     "input_schema": {"type": "object", "required": ["text"], "properties": {
         "text": {"type": "string", "description": "目标和完成标准，一两句，最多 200 字"},
         "evidence": {"type": "string", "description": "修改已写过的目标时提供：主人的新消息 msg:<消息 id> 或答复 ask:<问题 token>"}}}},
    {"name": "project_remember",
     "description": "记进专项记忆：这个专项里长期适用的决定、约束、联系人和事实，之后每次重建会话都会带上。"
                    "只记主人说过的或已经定下的，不写令牌、密码这类机密；同类同文的不重复记；主人在专项卡上删掉的不要再记回去。",
     "input_schema": {"type": "object", "required": ["kind", "text"], "properties": {
         "kind": {"type": "string", "enum": ["decision", "constraint", "contact", "fact"],
                  "description": "decision 决定，constraint 约束、做法和坑，contact 联系人，fact 事实"},
         "text": {"type": "string", "description": "条目本身，一句话，最多 200 字"}}}},
    {"name": "project_memory_revise",
     "description": "改专项记忆里已有的一条（id 是专项记忆每行开头〔〕里的）：口径变了、记错了、两条说的是一件事，都用它，"
                    "不要再追加一条“XXX 作废”。op：update 改这条的正文或种类（改之前的原文留在修改记录里）；"
                    "supersede 用新的替代旧的（text 写新条，或 by 写已有的一条的 id 来合并重复），旧的收进历史、不再每轮带上；"
                    "retire 这条不再成立或已办完，收进历史。不能改、替代或作废主人的长期约定（要改请问主人）；"
                    "主人的决定不能改正文，办完了才能 retire，主人有了更新的答复才能被那条 supersede。",
     "input_schema": {"type": "object", "required": ["op", "id"], "properties": {
         "op": {"type": "string", "enum": ["update", "supersede", "retire"],
                "description": "update 改正文或种类；supersede 用新条或已有的一条替代旧的；retire 收进历史"},
         "id": {"type": "string", "description": "要处理的那条的 id"},
         "text": {"type": "string", "description": "update、supersede 的新正文，一句话，最多 200 字"},
         "kind": {"type": "string", "enum": ["decision", "constraint", "contact", "fact"], "description": "可选，新的种类"},
         "by": {"type": "string", "description": "supersede 用：已有的一条的 id，由它替代旧的（合并重复）；和 text 二选一"},
         "why": {"type": "string", "description": "可选，一句话：为什么改（记进修改记录）"}}}},
    {"name": "project_style",
     "description": "主人说“少打扰我”“多报一点”这类时，改这个专项的汇报风格；只给要改的项。"
                    "report：ask_only 只在要主人定时说 / milestones 里程碑和完成 / each_thread 每个话题结束 / verbose 详细；"
                    "detail：一行 / 简 / 全。",
     "input_schema": {"type": "object", "properties": {
         "report": {"type": "string", "enum": ["ask_only", "milestones", "each_thread", "verbose"]},
         "detail": {"type": "string", "enum": ["一行", "简", "全"]}}}},
    {"name": "project_finish",
     "description": "目标和完成标准都达到、话题都结束了，收尾：专项记为做完。还有话题在跑或等主人时会拒绝；整理专项建出来、主人还没在里面说过话、你也没派过活的专项也会拒绝。"
                    "summary 写做成了什么，会作为做完的汇报：第一行一句话写结论，细节另起行。",
     "input_schema": {"type": "object", "required": ["summary"], "properties": {
         "summary": {"type": "string", "description": "最多 600 字（" + ZI_RULE + "）：第一行写结论，细节可以另起行"}}}},
    {"name": "project_branch",
     "description": "当推进中长出了独立于当前目标的另一件事（有自己的终点，不该把当前专项的目标撑大）时，把它带记忆种子分出去建一个新专项："
                    "自动继承当前专项有效的长期约定记忆（也可通过 memory_ids 额外带上指定的决定记忆），并可把当前专项里做这件新事且不在未完目标检查表上的话题（topics）一并迁过去。",
     "input_schema": {"type": "object", "required": ["title", "goal", "why"], "properties": {
         "title": {"type": "string", "description": "新专项的名字，简短清楚，最多 40 字"},
         "goal": {"type": "string", "description": "新专项的目标和完成标准，最多 2000 字"},
         "why": {"type": "string", "description": "一句话：为什么要分出这个新专项"},
         "topics": {"type": "array", "items": {"type": "string"},
                    "description": "可选，要一并迁去新专项的当前专项话题（T 号或 topic_id，不能是仍挂在未完检查表上的主线话题）"},
         "memory_ids": {"type": "array", "items": {"type": "string"},
                        "description": "可选，除默认继承长期约定外，额外拷去新专项的当前决定记忆 id 列表"},
         "workspace": {"type": "string", "description": "可选，新专项默认工作区名（不填沿用当前专项）"}}}},
)
TRIAGE_ENV = "COVEY_PROJECT_TRIAGE"
TRIAGE_TOOLS = (
    {"name": "project_answer",
     "description": "替主人答专项里一个话题交给你的选择题（题目在“专项状态”的“交给你的话题问题”里）。只答能依据专项记忆和主人定过的事回答的"
                    "（专项记忆里的“待核对参考”是你整理的，不能单独作为依据）；"
                    "每题都要答，答案必须是选项原文，多选的给数组。拿不准就用 project_escalate，不要猜。回答会注明是负责人替主人答的，话题照常往下做，"
                    "也会记进专项卡的分流记录，主人看得到、可以点“不对”。",
     "input_schema": {"type": "object", "required": ["thread", "answers"], "properties": {
         "thread": THREAD,
         "answers": {"type": "object", "description": "题目 id（或题目原文）→ 选项原文；多选的给数组",
                     "additionalProperties": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]}}}}},
    {"name": "project_escalate",
     "description": "专项里一个话题交给你的问题，你答不了或不该替主人答，转给主人：问题卡马上发给主人，卡上带上你写的 why。"
                    f"拿不准、涉及{ASK_SHORT}或别的撤不回的操作，都转。3 分钟没人处理也会自动转给主人。"
                    "手机上主人只看得到这张卡：能写就写 context（这题在改什么）和 recommend（你推荐哪个选项，原文）、if_not（不选它的代价）。",
     "input_schema": {"type": "object", "required": ["thread", "why"], "properties": {
         "thread": THREAD, "why": {"type": "string", "description": "一句话：为什么要主人定"},
         "context": {"type": "string", "description": "可选，背景一句话：这题在改什么、为什么现在问（最多 120 字）"},
         "recommend": {"type": "string", "description": "可选，你推荐的选项（写选项原文）"},
         "if_not": {"type": "string", "description": "可选，一句话：不选推荐项的代价（写了 recommend 才有用）"}}}},
)
COLLAB_ENV = "COVEY_COLLAB"
CHECKLIST_ITEM = {"type": "object", "properties": {
    "id": {"type": "string", "description": "要改的条目 id（状态包“目标检查表”里每行开头的，如 c2）；新加的不填"},
    "criterion": {"type": "string", "description": "完成标准，一句话（最多 200 字）；新加的必填"},
    "title": {"type": "string", "description": "短标题，不超过 14 字，网页上就用它叫这一条；新加的必填，已有条目缺的要补"},
    "topic": {"type": "string", "description": "交付这一条的话题：这个专项的话题的 T 号或 topic_id；还没派的不填，写空串清掉"},
    "topics": {"type": "array", "items": {"type": "string"}, "description": "也参与的话题，整组替换，最多 6 个"},
    "needs": {"type": "array", "items": {"type": "string"}, "description": "它依赖的条目 id（要先满足的），最多 6 个"},
    "evidence": {"type": "string", "description": "证据在哪：提交号、产物路径、topic_read 看到的检查点自检；标 done 必填"},
    "gap": {"type": "string", "description": "还缺什么、下一步谁做；标 blocked 写卡在哪，标 dropped 写主人为什么不要了"},
    # Not "": Gemini refuses a declaration with an empty enum value (agy's leads failed each turn with 400, T839).
    "waiting_on": {"type": "string", "enum": ["owner", "none"], "description": "下一步在主人手上写 owner，不在主人手上写 none"},
    "stage": {"type": "string", "enum": ["deployed", "none"], "description": "已上线待线上实测写 deployed，取消标记写 none"},
    "state": {"type": "string", "enum": ["open", "done", "blocked", "dropped"],
              "description": "open 没满足（新加的默认）/ done 有证据满足了 / blocked 卡住 / dropped 主人说不做了"}}}
PROGRESS_TOOLS = (
    {"name": "project_progress",
     "description": "看本专项新结果。可用 search 查编号或名称，import_job 补录一个已交付的任务。记录取舍需 id、choice、reason。"
                    "只有核实了证据才采用。parents 省略沿用旧关系，空数组清除。不会改变目标、派活或授予权限。",
     "input_schema": {"type": "object", "properties": {
         "search": {"type": "string"}, "import_job": {"type": "integer", "minimum": 1},
         "id": {"type": "string"}, "choice": {"type": "string", "enum": ["采用", "保留", "停试", "待复核", "撤回"]},
         "reason": {"type": "string"}, "next": {"type": "string", "description": "谁接下来做什么"},
         "parents": {"type": "array", "maxItems": 6, "items": {
             "type": "object", "required": ["id", "kind", "part"], "properties": {
                 "id": {"type": "string"}, "kind": {"type": "string", "enum": ["演进", "沿用", "回退", "另试"]},
                 "part": {"type": "string", "description": "从这条来源沿用或改变了什么"}}}}}}},
)

CHECKLIST_TOOLS = (
    {"name": "project_checklist",
     "description": "维护这个专项的目标检查表：把完成标准拆成几条，每条写清短标题、由哪个话题交付、依赖哪几条、证据在哪、还缺什么。"
                    "第一轮写，目标变了再改；收到话题的交付或协作缺口时对照它查漏项、冲突和依赖，再更新。"
                    "话题说做完只是它的说法：核对过证据才标 done；主人说不要了的才标 dropped。"
                    "还有 open、blocked 的条目或没处理的协作缺口时，project_finish 会拒绝收尾。"
                    "缺口处理完（补齐了、或主人说不用补）用 close_gaps 写怎么处理的。什么都不传就是看现在的检查表。",
     "input_schema": {"type": "object", "properties": {
         "read_id": {"type": "string", "description": "只读一条完整检查项，如 c12。不可与修改参数同用。"},
         "items": {"type": "array", "maxItems": 20, "items": CHECKLIST_ITEM,
                   "description": "要新加或修改的条目；改的只写要改的项"},
         "close_gaps": {"type": "array", "items": {"type": "object", "required": ["gap", "how"], "properties": {
             "gap": {"type": "string", "description": "缺口 id（状态包“没处理的协作缺口”里每行开头的，如 g1a2b3c）"},
             "how": {"type": "string", "description": "一句话：怎么处理的（谁补了、证据在哪，或主人说不用补）"}}}}}}},
)
EVIDENCE = {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string"},
            "description": "替主人答题的依据：专项记忆条目的 id（状态包专项记忆每行开头〔〕里的，如 0123456789abcdef-2），"
                           "或主人在这个专项里的原话 msg:<消息 id>（状态包“主人在专项里说过的话”里的）。"
                           "只有主人说的、仍有效的才算依据；待核对参考、作废、做完、被替代或只限当次的会被拒绝，"
                           "被拒了就用 project_escalate 转给主人。"}
EVIDENCE_NOTE = "开了协作，要写 evidence：Bridge 核对每条依据，没有主人说的、仍有效的依据就拒绝，回答记着依据，主人核对得到。"
DOWNGRADE_TOOL = {
    "name": "project_downgrade",
    "description": "拆下来只有一条线、一个话题就能做完时，把这个专项降为普通话题（和主人在专项卡上点「不要专项」一样）："
                   "专项取消，它的话题变回普通话题、自己做完，你这一轮结束后就退出。专项里有两个以上话题时会拒绝。"
                   "why 写一句为什么只有一条线。",
    "input_schema": {"type": "object", "required": ["why"], "properties": {
        "why": {"type": "string", "description": "一句话：为什么只有一条线（最多 200 字）"}}}}
TOPIC_FIRST_TOOLS = (DOWNGRADE_TOOL,)
STEWARD_TOOLS = (
    {"name": "project_coordinate",
     "description": "仅幕僚长：在原授权和承诺内向点名专项的负责人发协调建议，不是主人授权，不代答。",
     "input_schema": {"type": "object", "required": ["pid", "text"], "properties": {
         "pid": {"type": "string", "description": "主人交办列表中的专项完整 id"},
         "text": {"type": "string", "description": "必要事实、可逆的下一步和需核对的结果"}}}},
)
STEWARD_NAMES = frozenset({"project_coordinate", "project_goal", "project_note", "project_ask", "project_ask_close",
                           "project_checklist", "project_finish", "project_answer", "project_escalate"})
PROJECT_NAMES = tuple(tool["name"] for tool in PROJECT_TOOLS + TRIAGE_TOOLS + CHECKLIST_TOOLS + PROGRESS_TOOLS + TOPIC_FIRST_TOOLS + STEWARD_TOOLS)
LEAD_ASK_TOOL = "project_ask"


def with_evidence(tool) -> dict:
    """project_answer as the lead sees it with 协作 on: ``evidence`` required, its description saying so; others as they are."""
    if tool["name"] != "project_answer":
        return tool
    schema = tool["input_schema"]
    return {**tool, "description": tool["description"] + EVIDENCE_NOTE,
            "input_schema": {**schema, "required": [*schema["required"], "evidence"],
                             "properties": {**schema["properties"], "evidence": EVIDENCE}}}


def review_tool(tool):
    answering = tool["name"] == "project_answer"
    fields = with_evidence(tool)["input_schema"]["properties"]
    params = {"token": {"type": "string", "description": "交给你审阅的原题编号"},
              **{k: v for k, v in fields.items() if k != "thread"}}
    if not answering:
        params["context"] = {"type": "string", "description": "你的跨专项判断"}
        params["recommend"] = {"type": "string", "description": "推荐选项的原文"}
        params["if_not"] = {"type": "string", "description": "不选推荐项的代价"}
    return {"name": tool["name"],
            "description": ("仅用来源专项有效的主人依据逐题代答，不替主人做取舍或授权。" if answering
                            else "就原题给主人发一张问题卡，附跨专项判断、推荐选项和不选的代价。"),
            "input_schema": {"type": "object", "required": list(params), "properties": params}}


RENAMED_TOOLS = {"project_thread_start": "project_topic_start", "project_thread_send": "project_topic_send"}


def current_name(name):
    """``name``, or the new name of a tool the list no longer has under it (RENAMED_TOOLS)."""
    return RENAMED_TOOLS.get(name, name) if isinstance(name, str) else name


LEAD_READ = ("topics_list", "topic_read", "topics_search", "workspaces_list", "models_health")


PROJECTS_ENV = "COVEY_PROJECTS"
START_WHEN = ("这件事要分成几个话题、跨几天持续推进（例如主人要长期跟进、反复推进），"
              "或主人直接说“开个专项”“转成专项”时填 true：不开普通话题，开一个专项，由它的负责人去开专项的话题。")
START_HOW = ("这时 title 是专项名，prompt 写目标和完成标准（主人的说法），"
             "workspace 是负责人和专项的话题默认用的工作区；"
             "harness、model、effort 这时是负责人用的，主人点名负责人用哪个（如“负责人用 Codex”）才填，"
             "负责人只能用能接 Bridge 工具的 Harness（不行时这次调用会说明）；主人要专项的话题用哪个模型，写进 prompt，负责人开话题时照办；"
             "主人要把已有的话题收进这个专项时，把它们的 T 号放进 topics；拿不准就不要填")
START_PROJECT = {"type": "boolean", "description": START_WHEN + START_HOW}
OPEN_WHEN = ("有终点、要拆成几条互相咬合的线、并且占管家规则里开专项那条的五种情形之一，或主人直接说“开个专项”“转成专项”时"
             "填 true：开一个专项，由它的负责人去开专项的话题；只有一条线的、讲措辞口味要主人反复微调的开普通话题，不填。")
START_PROJECT_FIRST = {"type": "boolean", "description": OPEN_WHEN + START_HOW}
COORDINATE = {"type": "array", "minItems": 1, "items": {"type": "string"},
              "description": "仅幕僚长：主人点名的专项完整 id（1 个及以上在做的普通专项）"}
APPEND_COORDINATE = {"type": "array", "minItems": 1, "items": {"type": "string"},
                     "description": "仅幕僚长：主人明确要求向这位正在跟进的幕僚长追加的在做普通专项完整 id（1 个及以上）；"
                                    "不可与 topics 同填，讨论、提问或暂缓不算交办"}
START_TOPICS = {"type": "array", "items": {"type": "string"},
                "description": "只在 project 为 true 时用：主人要收进这个专项的已有话题，T 号（如 T531）或话题 id，一个一项。"
                               "它们会直接挂进专项、交给负责人跟进，正在跑的不打断，等主人回答的问题仍归主人；"
                               "挂不上的（没找到、已在别的专项里）回复里会逐个说，要转告主人。只写在 prompt 里不会挂上"}
SEND_PROJECT = {"type": "boolean", "description": "主人要把这件事长期跟进、分成几个话题跨几天推进，或直接说“转成专项”“开个专项”时填 true："
                                                  "这个话题会转成专项（只在转成专项打开时生效）；一般的补充、拿不准的都不要填"}
SEND_PROJECT_FIRST = {"type": "boolean", "description": "这件事满足管家规则里开专项的门槛，或主人直接说“转成专项”“开个专项”时填 true："
                                                        "这个话题会转成专项（只在转成专项打开时生效）；只有一条线的、一般的补充、拿不准的都不要填"}
BUTLER_PROJECT_TOOLS = (
    {"name": "projects_list",
     "description": "列出主人的专项：id、名字、状态（在做、停住、收起、做完、已取消；收起是没有要做的事放久了，有新的事会自动展开）、专项的话题的 T 号、负责人最近记的一句。在做的专项都列出（最近有动静的在前），停住和收起的列最近 30 个，做完的列最近 3 个。"
                    "主人问专项进展、要给专项加话、或要判断某件事是不是已有专项的一部分时先用它（每一轮的快照里也列着在做的和收起的专项）。",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "project_send",
     "description": "把主人的话交给一个专项的负责人：它正在跑就作为补充，已经停了就开它的下一轮。新的事和某个专项是同一件事，就用它交给那个专项，收起的专项会随之重新展开；拿不准是不是同一件事，用 topic_start 开普通话题，不要硬归；主人说“这是 X 的事”就归进 X。专项的话题不能用 topic_send 转话，只能经负责人。"
                    "text 写这次交给它的内容：主人要改的目标、要加的事、对某个话题的意见，用主人的说法，不含路由用语和本机路径；"
                    "主人原话 Bridge 会附上。pid 是专项的 id（projects_list 里的，或名字）。" + DONE,
     "input_schema": {"type": "object", "required": ["pid", "text"], "properties": {
         "pid": {"type": "string", "description": "专项的 id（projects_list 里的），或它名字里的几个字"},
         "text": {"type": "string", "description": "交给负责人的内容：主人这次要它做或改的事"},
         "attachments": SEND_ATTACHMENTS,
         "message": MESSAGE_SHORT,
         "topics": {"type": "array", "items": {"type": "string"},
                    "description": "可选：主人要收进这个专项的已有话题，T 号（如 T531）或话题 id，一个一项。直接挂进专项、交给负责人跟进，"
                                   "正在跑的不打断，等主人回答的问题仍归主人；挂不上的（没找到、已在别的专项里）回复里会逐个说，要转告主人"},
         "coordinate": APPEND_COORDINATE}}},
)
TIDY_ENV = "COVEY_PROJECT_TIDY"
TIDY_TOOL = {
    "name": "projects_tidy",
    "description": "整理专项：把现有专项和最近 7 天动过的话题重新看一遍，在后台跑，结果是私聊里的一张“整理专项”卡（能归进已有专项的直接归，"
                   "新建、合并、拆开、改名等主人点「好」才做）。主人说“整理一下专项”“看看哪些该建专项”时用它；只整理某一部分时把那个词或专项 id 放进 scope。"
                   "正在整理时它只回现在读到第几个，不会再开一次。用了以后告诉主人已经开始、结果会发到私聊，不要自己列建议。",
    "input_schema": {"type": "object", "properties": {
        "scope": {"type": "string", "description": "只整理和这个有关的：一个词（如“Covey”）或专项 id；空就是全部"}}}}
START_LANE = {"type": "string", "enum": ["main", "side"],
              "description": "可选：指定主线（main）或副线（side）。工作日白天静默窗口仅主线主动打扰，副线静默等待；不填默认副线（或继承所属专项）。"}
LANE_TOOL = {
    "name": "project_lane",
    "description": "切换某专项的主线（main）/ 副线（side）属性。工作日白天（默认 09:30–18:30）仅主线可主动提醒和发问题卡，副线仅在话题内落盘静默等待。"
                   "主人用一句话要求把某专项设为主线或副线时立即调用；负责人调用时可省略 pid 默认切换当前专项。",
    "input_schema": {"type": "object", "required": ["lane"], "properties": {
        "pid": {"type": "string", "description": "专项的 id（projects_list 里的）或专项名称关键字；负责人调用时可省略"},
        "lane": {"type": "string", "enum": ["main", "side"], "description": "目标赛道：main（主线）或 side（副线）"}}}}
BUTLER_PROJECT_NAMES = tuple(tool["name"] for tool in BUTLER_PROJECT_TOOLS) + (TIDY_TOOL["name"], LANE_TOOL["name"])


def tidy_listed(environ) -> bool:
    return str(cenv.get(TIDY_ENV, "", environ)).strip().lower() in ("suggest", "auto")


def project_butler_tools(tools, tidy=False, first=False, lane_on=False) -> tuple:
    """``tools`` with ``project`` on topic_start (and ``topics``, the existing topics a project takes in) and topic_send, and
    the projects_list and project_send tools last (and projects_tidy, ``tidy``). ``first``: 话题优先 on."""
    changed = []
    start, send = (START_PROJECT_FIRST, SEND_PROJECT_FIRST) if first else (START_PROJECT, SEND_PROJECT)
    for tool in tools:
        extra = {"topic_start": {"project": start, "topics": START_TOPICS, "coordinate": COORDINATE,
                                 **({"lane": START_LANE} if lane_on else {})},
                 "topic_send": {"project": send}}.get(tool["name"])
        if extra is not None:
            schema = tool["input_schema"]
            tool = {**tool, "input_schema": {**schema, "properties": {**schema["properties"], **extra}}}
        changed.append(tool)
    return tuple(changed) + BUTLER_PROJECT_TOOLS + ((TIDY_TOOL,) if tidy else ()) + ((LANE_TOOL,) if lane_on else ())


AUTOWAKE_ENV = "COVEY_PROJECT_AUTOWAKE"
WOKEN = "话题结束后会有下一轮叫醒你。"
NOT_WOKEN = "话题结束不会叫醒你（没开叫醒负责人）：它的回执留在收件箱，主人下次找你时再读。"
assert any(tool["name"] == "project_topic_start" and WOKEN in tool["description"] for tool in PROJECT_TOOLS)


def lead_tools(environ=None) -> tuple:
    """The lead's tools; the two of the question triage with COVEY_PROJECT_TRIAGE=1 in ``environ``; with COVEY_COLLAB=1 there
    also project_checklist, and project_answer asks for its ``evidence`` (``with_evidence``). An ``environ`` without
    COVEY_PROJECT_AUTOWAKE=1 has project_topic_start say no turn comes when its topic ends (NOT_WOKEN). With COVEY_TOPIC_FIRST
    on in ``environ``, project_downgrade last (TOPIC_FIRST_TOOLS)."""
    first = environ is not None and topic_first.enabled(environ)
    triage = environ is not None and str(cenv.get(TRIAGE_ENV, "", environ)).strip() == "1"
    collab = environ is not None and str(cenv.get(COLLAB_ENV, "", environ)).strip() == "1"
    asked = tuple(map(with_evidence, TRIAGE_TOOLS)) if collab else TRIAGE_TOOLS
    if environ is not None:
        from covey.core import butler, projects

        state = cenv.get(butler.STATE_ENV, "", environ)
        pid = cenv.get(LEAD_ENV, "", environ)
        if state and pid and "coordinating" in projects.read_record(state, pid):
            allowed = PROJECT_TOOLS + (CHECKLIST_TOOLS if collab else ())
            return STEWARD_TOOLS + tuple(map(review_tool, TRIAGE_TOOLS)) + tuple(tool for tool in allowed if tool["name"] in STEWARD_NAMES)
    tools = PROJECT_TOOLS
    if environ is not None and str(cenv.get("COVEY_PROJECT_PROGRESS", "", environ)).strip() == "1":
        tools += PROGRESS_TOOLS
    if environ is not None and str(cenv.get(AUTOWAKE_ENV, "", environ)).strip() != "1":
        tools = tuple({**tool, "description": tool["description"].replace(WOKEN, NOT_WOKEN)}
                      if tool["name"] == "project_topic_start" else tool for tool in tools)
    lane_on = environ is not None and lanes.enabled(environ)
    peer_on = environ is not None and peer_listed(environ)
    return (tuple(tool for tool in TOOLS if tool["name"] in LEAD_READ) + (PEER_TOOLS if peer_on else ())
            + tools + (CHECKLIST_TOOLS if collab else ())
            + (asked if triage else ()) + (TOPIC_FIRST_TOOLS if first else ()) + ((LANE_TOOL,) if lane_on else ()))


def listed(environ) -> tuple:
    """The tools the MCP server lists in ``environ``: TOOLS, with the knowledge tools when COVEY_KNOWLEDGE is
    1 and history_search when COVEY_HISTORY_CMD is an absolute path; with COVEY_BUTLER_RULES=1 topic_start's
    description is the butler's (``butler_tools``). A project's lead (COVEY_PROJECT_LEAD set) has ``lead_tools``."""
    if str(cenv.get(LEAD_ENV, "", environ)).strip():
        return lead_tools(environ)
    extra = KNOWLEDGE_TOOLS if str(cenv.get(KNOWLEDGE_ENV, "", environ)).strip() == "1" else ()
    if str(cenv.get(HISTORY_ENV, "", environ)).strip().startswith("/"):
        extra += HISTORY_TOOLS
    if peer_listed(environ):
        extra += PEER_TOOLS
    tools = TOOLS + extra
    tools = butler_tools(tools) if str(cenv.get(BUTLER_RULES_ENV, "", environ)).strip() == "1" else tools
    if str(cenv.get(PROJECTS_ENV, "", environ)).strip() != "1":
        return tools
    return project_butler_tools(tools, tidy_listed(environ), topic_first.enabled(environ), lanes.enabled(environ))
