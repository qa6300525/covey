"""忙时快问 (docs/architecture.md 忙时快问, T1213): whether the owner's message in a topic's thread, sent while the topic runs a long
turn, only asks how it stands (its progress, where it is, its conclusion), so the Bridge answers it in a read-only look
(app/steer/quick_ask.py) instead of handing it to the running turn as a 补充 that waits for the turn's end.

``status_query`` is held to be sure: a short single question that names how the work stands (ASKS) and says nothing that would
change it (CHANGES, core/steer.py URGENT, core/memory.py CUES), no link, path, code or other topic's T number. Anything it is not
sure of is False, and the message goes on as a 补充 exactly as before: a real 补充 taken for a question would be lost to the
running turn, a question taken for a 补充 only waits. Standard library only."""
from __future__ import annotations

import re

from covey.core.memory import CUES
from covey.core.steer import URGENT

MAX_CHARS = 40  # A question longer than this is more than a question.
# How the work stands: its progress, where it is, how long yet, what it found.
ASKS = re.compile(r"进度|进展|到哪了|到哪一步|到哪儿了|做到哪|跑到哪|怎么样了|咋样了|如何了|好了吗|好了没|完成了吗|完成没|做完了吗|做完没|"
                  r"跑完了吗|跑完没|还要多久|还得多久|多久能好|多久能完|多久好|卡住了吗|卡住了没|卡在哪|卡哪了|在干什么|在干嘛|在做什么|"
                  r"在忙什么|在跑什么|结论是什么|结论呢|结论是啥|结果呢|结果如何|结果怎么样|结果是什么|现在什么情况|什么情况了|现在情况|"
                  r"现状|状态如何|状态怎么样")
# Words that would change the work, or ask for more of it: never a quick look.
CHANGES = re.compile(r"改|换|加|删|别|不要|不用|先|再|重新|重跑|重来|重启|停|暂停|继续|接着|顺便|另外|补充|帮我|请你|给我|跑一下|试试|试一下|"
                     r"提交|部署|上线|合入|合并|回滚|revert|kill|应该|必须|要求|注意|然后|同时|还有|另|把|能不能|可不可以|可以|"
                     r"要不要|是否|行不行|直接|顺手|记得|务必|一定|只|不行|不对|错了|有问题|为什么|为啥|怎么回事|就|如果|的话|"
                     r"超过|发|写|贴|提|同步|通知|告诉|显示|输出|生成|上传|下载|整理|总结", re.IGNORECASE)
OUTSIDE = re.compile(r"https?://|www\.|`|/|\\|\bT\d{2,}\b|#\d+|@")
# A second clause, inside: one question alone is a look (a trailing question mark is taken off first, ``squash``).
STOPS = re.compile(r"[。！!；;？?，,、：:\s]")


def squash(text) -> str:
    """``text`` with its whitespace one space and its ends stripped of spaces and question marks."""
    return " ".join(str(text or "").split()).strip(" ?？~～")


def status_query(text) -> bool:
    """Whether ``text`` (the owner's own words: no quote, no topic root, no attachment) only asks how the work stands (the
    module): one short question, sure, else False."""
    words = squash(text)
    if not words or len(words) > MAX_CHARS or STOPS.search(words) or OUTSIDE.search(words):
        return False
    if CHANGES.search(words) or URGENT.search(words) or any(cue in words for cue in CUES):
        return False
    return bool(ASKS.search(words))
