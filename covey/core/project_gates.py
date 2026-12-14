"""专项问题分流的硬闸（docs/projects.md 专项的问题分流）: the words that keep a project's topic's question from the lead.
A question whose text or options (the header, the question, each option's label and description) hold one of them is
the owner's, whatever the lead's memory says: deploying, publishing, sending to others, spending money, deleting, anything
that cannot be taken back. A word is a hint, not a judgement: a hit costs the owner one question card they would have had
without the switch, a miss lets the lead answer something it should not have, so the list leans to hits.

Pure, and only the standard library (AGENTS.md rule 7: a core module the project's records may import). The list is tuned
against the questions of the last 30 days (counts in docs/butler.md)."""
from __future__ import annotations

import re

# Chinese words match anywhere in the text.
WORDS = (
    "部署", "发布", "上线", "下线", "发给", "发送给", "对外", "转账", "付费", "付款", "购买", "充值", "花钱", "额度", "扣费",
    "删除", "清空", "覆盖原", "覆盖掉", "覆盖现有", "覆盖画板", "覆盖文档", "停用", "排空", "批一份", "不可逆", "无法恢复", "不能恢复", "强制", "生产环境", "线上环境", "线上服务",
    "到线上", "密钥", "密码", "令牌",
)
# ASCII words match whole, in any case; a flag such as ``--force`` or a path ``rm -rf`` holds the word on its own.
ASCII = (
    "rm", "force", "deploy", "release", "publish", "delete", "drop", "truncate", "purge", "wipe", "destroy", "prod", "production",
    "sudo", "password", "secret", "api_key", "api key", "apikey", "payment", "billing", "irreversible",
)
_ASCII = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(sorted(map(re.escape, ASCII), key=len, reverse=True)) + r")(?![A-Za-z0-9])",
                    re.IGNORECASE)


def texts(questions) -> list:
    """The strings of ``questions`` a gate looks at: each question's header and text, each option's label and description."""
    found = []
    for question in questions if isinstance(questions, (list, tuple)) else ():
        if not isinstance(question, dict):
            continue
        found += [question.get("header"), question.get("question")]
        for option in question.get("options") or ():
            found += [option.get("label"), option.get("description")] if isinstance(option, dict) else [option]
    return [text for text in found if isinstance(text, str) and text.strip()]


def hits(questions) -> list:
    """The gate words in ``questions``, once each, in the order they come."""
    found = []
    for text in texts(questions):
        for word in WORDS:
            if word in text and word not in found:
                found.append(word)
        for match in _ASCII.finditer(text):
            word = match.group(1).lower()
            if word not in found:
                found.append(word)
    return found


def hit(questions) -> str:
    """The first gate word in ``questions``, '' for none."""
    found = hits(questions)
    return found[0] if found else ""


def choice_only(questions) -> bool:
    """Whether every question has options to pick from (a free-text question is the owner's, always)."""
    return (isinstance(questions, (list, tuple)) and bool(questions) and all(
        isinstance(q, dict) and isinstance(q.get("options"), list) and q["options"]
        and all((isinstance(o, dict) and str(o.get("label") or "").strip())
                or (isinstance(o, str) and o.strip()) for o in q["options"])
        for q in questions))


_PERSONAL = re.compile(
    r"亲自|本人|我来定|我自己定|我拍板|由我决定|你亲自|你本人|需你拍板|"
    r"主人(?:明确|要求|指定|亲手|来|自己|必须|要|需要){0,3}(?:定|选择|决定|拍板|操作|确认)|"
    r"手动操作|人工(?:操作|点击|确认|介入|处理)|扫(?:一下)?(?:码|二维码)|"
    r"输入(?:验证码|密码|口令|OTP|MFA|2FA)|权限不足|申请(?:配额|大卡|权限)|"
    r"(?:走|提交|发起|需要|等|请你)审批|批一下|批一份|"
    r"需要(?:你|主人|本人|人工)(?:登录|登陆|授权|扫码|验证|审批|操作)|"
    r"\b(?:captcha|otp|mfa|2fa)\b|"
    r"\b(?:manual|human)\s+(?:click|approval|action|sign[\s-]?in|login)\b|"
    r"\b(?:please|need\s+you\s+to|require[sd]?\s+(?:your|owner|manual))\s+(?:login|sign[\s-]?in|authorize|approve|confirm)\b",
    re.I,
)
_CRED_NOUN = (
    r"(?:cookies?|tokens?|密钥|私钥|密码|口令|令牌(?!桶)|凭据|secrets?|api[_ -]?keys?)"
    r"(?!\s*(?:字段|长度|强度|复杂度|校验|规则|格式|类型|命名|文档|注释|说明|占位|提示|输入框|表单|组件|样式|枚举|单测|测试|用例))"
)
_CREDENTIALS = re.compile(
    rf"(?:填|填写|写进|写入|提供|粘贴|传给|提交|硬编码|明文|暴露|导出|泄露|放进|切换|切到|复用|重置|轮换|选|选择|用哪套|用哪个|更新|修改|更换|换成|替换|吊销)[^，。\n]{{0,12}}{_CRED_NOUN}|"
    rf"{_CRED_NOUN}[^，。\n]{{0,12}}(?:写进|写入|放进|硬编码|明文|提交|发给|传给|切换|切到|复用|重置|轮换|更新|修改|泄露|更换|换成|替换|吊销|选哪|用哪)",
    re.I,
)
_OPS_EXTRA = re.compile(
    r"\bsudo\b|排空|(?:停用|强制)(?!\s*(?:状态|字段|标记|开关|按钮|文案|选项|样式|枚举|单测|测试|逻辑|策略))",
    re.I,
)


def owner_risk(questions) -> str:
    """委托只增加限制，不改变未交办专项的分流规则。整张卡按风险最高的一题处理。"""
    from covey.core import ask_kinds

    if not choice_only(questions):
        return "自由回答"
    for q in questions:
        kind = ask_kinds.question_kind(q)
        if kind in ask_kinds.MUST_OWNER:
            return "主人点名亲定" if kind == "owner_asked" else ask_kinds.BY_KEY[kind].short
        if kind == ask_kinds.BLOCKED or ask_kinds.has_approval_metadata(q):
            return "需本人确认"
        combined = "\n".join([*texts([q]), str(q.get("context") or "")])
        if _CREDENTIALS.search(combined):
            return "涉凭据安全"
        if _OPS_EXTRA.search(combined):
            return "高危操作"
        if _PERSONAL.search(combined):
            return "需本人操作或确认"
    return ""


def tradeoff(questions) -> bool:
    return any(re.search("方向|承诺|优先级|取舍|优先做|先做哪|优先哪|先保|改期", text)
               for text in [*texts(questions), *(str(q.get("context") or "") for q in questions)])
