"""照常要问用户的五类事 (部署、删除、花钱、对外发送、占机器) in one place: their short and long names, the words that say a text
is of one of them, and the kind of a checkpoint question with the rule that a declared kind never lowers what its words say.

- ``KINDS``: one ``AskKind`` each, in the order the prompts name them. ``SHORT`` and ``LONG`` are core/checkpoint.py's
  ``ASK_SHORT`` and ``ASK_KINDS`` (they are these, character for character).
- The words (WAVE12 W1-A, P1-1): what app/questions/question_dedup.py's five classes and core/project_gates.py's hard gate each listed,
  put together, plus the wordings the Wave 0 review found both missed (restarting the Bridge or a service, a person told by
  name, English verbs in their longer forms: deployment, deleting, released). ``zh`` are matched anywhere; ``en`` are
  patterns (English stems that match longer words, whole short words, and the Chinese wordings with a gap or a word they
  must not be part of: 通知 but not 通知卡片, 买 but not 买家, 覆盖 of others' work but not 覆盖检查, stable the channel but
  not stable sort). A hit costs the owner one question he would have had anyway, a miss lets a turn or the lead decide what
  was his, so the lists lean to hits; a negation (不部署) still hits. 花钱's words also name the parts of a product being
  built (订阅 a store or a topic, 下单接口, 充值页面, 升级到 Pro 的入口, 100 美元 as a test's value). They still lean to hits:
  订阅 unless it is a noun (订阅数) or what is subscribed to in its clause is code or data; a word of paying unless the part
  of a product it names follows it; a sum of money unless its clause puts it in code or a test or it is written right
  there (写 100 美元). 下单 and 升级到 Pro need the owner's act (下单 at the end of its clause, not 用户下单 or 下单 API),
  and a bill its paying.
- ``classify``: the first of the five a text's words say, '' for none, checked in app/questions/question_dedup.py's order (``ORDER``:
  deleting first). ``words_in``: each word or pattern of the five a text holds, as it is written there, with its kind.
- ``question_kind``: a question's kind (``QUESTION_KINDS``). Its words go first: when they say one of the five, that is
  the kind whatever the question declares (``blocked``, ``other``, ``owner_asked``); only otherwise does a declared kind
  count. A declared kind may raise a question to the owner's, never lower it.

Read by core/checkpoint.py (the names), core/project_gates.py (the gate's words), app/questions/question_dedup.py (its five classes).
Standard library only: a core module the project's records and an extension's isolated interpreter may import.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

# A gap inside one clause: what may stand between a verb and what it is done to.
_GAP = r"[^，。,;；？?！!\n]"
# An English word's edges: \b does not hold between a Chinese character and a letter (both are word characters), so 要deploy吗
# and 推到main need these; excluding underscore avoids matching snake_case identifiers like release_notes or notify_owner.
_W, _E = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"


# 花钱's words also name things in code (订阅 a store, 下单 API, 充值页面, 100 美元 in a test). Whitespace and digit runs are bounded
# where two of them could meet ({0,2}, {1,3}): an unbounded pair goes quadratic on a long run of either (a pasted CSV, a log).
_END = r"(?=\s{0,3}(?:[吗吧呢么嘛了啊呗不？?。！!，,；;：:）)\n]|行|可以|好不|还是|or\b|$))"  # The clause ends here, or asks it.
_TIER = r"(?:pro|plus|premium|enterprise|(?-i:Max|MAX|Team|Business|Ultra|Paid))"  # A paid tier; max or team in code is lower case.
_PLAN = (rf"(?:{_W}{_TIER}{_E}|{_W}(?:plan|tier|membership|seats?){_E}|会员|套餐|年卡|月卡|一年|半年|一个月"
         r"|(?:个人|专业|企业|团队|付费|高级|旗舰|家庭|学生|商业)版)")
_LABEL = r"""(?!\s{0,2}(?:的|之后|以后|后|时)|['"”’」』])"""  # 升级到 Pro 的入口, “升级到 Pro”按钮: a label or what follows the act.
# 订阅 / 订个 / subscribe to count unless 订阅 is a noun (订阅数, 订阅模式) or what is subscribed to, in its clause, is code or
# data (a store, a topic, its 变化) or a free thing of the calendar (会议室).
# A noun before it makes a compound naming a mechanism (事件订阅, 频道订阅, 组件订阅, 客户端订阅, 重复订阅, 取消订阅, 的订阅).
_SUBSCRIBE = (r"(?<![件端道息题复消退的])(?:订阅|订(?:个|一个|一份|一年|半年|一个月))"
              r"(?![者数量率号制]|模式|关系|列表|状态|逻辑|功能|模块|接口|回调|方式|事件|消息|主题|源|地址|链接|邮件|表单)")
_SUBSCRIBED_CODE = (r"(?:消息|事件|变化|变更|更新|通知|主题|频道|队列|回调|推送|日志|状态|仓库|话题|公众号|告警|指标|字段|接口|信号"
                    r"|流(?!量)|会议室|闹钟|日程|提醒"
                    rf"|{_W}(?:stores?|states?|observables?|subjects?|signals?|contexts?|events?|topics?|channels?|queues?|streams?"
                    r"|feeds?|rss|atom|webhooks?|hooks?|messages?|updates?|changes?|notifications?|sockets?|websockets?|graphql"
                    r"|kafka|redis|mqtt|sns|sqs|pub/?sub|emitters?|listeners?|bus|repos?|repository|issues?|prs?|threads?|tickets?"
                    rf"|commits?|branch(?:es)?|logs?|metrics?|alerts?|filters?|selectors?|slices?|zustand|redux|mobx|rxjs|vuex|pinia"
                    rf"|newsletters?|calendars?|status){_E})")
_OTHERS = r"(?<!用户)(?<!客户)(?<!买家)(?<!顾客)(?<!模拟)(?<!测试)"  # Someone else's order, or a test's, is not the owner's.
_FIGURE = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"  # 1,240 or 1240 or 2.5; never a run of commas.
_SUM = (rf"(?:(?:{_FIGURE}|[0-9]{{0,6}}[一二两三四五六七八九十百千万几][0-9一二两三四五六七八九十百千万几]{{0,8}})\s{{0,2}}(?:多|余|来)?\s{{0,2}}"
        r"(?:块钱|美元|美金|欧元|英镑|日元|人民币)"
        # 元 and 刀 only after a figure: 二元分类, 一元函数 and 一刀切 are no money; 块 only when no thing counted follows (2 块 SSD,
        # 分成 4 块).
        rf"|{_FIGURE}\s{{0,2}}(?:多|余|来)?\s{{0,2}}(?:元(?![素组数])|刀(?![片具切])|bucks|(?-i:USD|RMB|CNY)"
        r"|块(?=\s{0,2}(?:钱|左右|上下|以内|出头)))"
        # $1 is a shell or regex variable: a single figure after $ needs a price's sign after it.
        r"|\$\s?(?:[0-9]{2,}|[0-9](?:\.[0-9]|\s{0,2}(?:/|per\b|a\s(?:month|year)|每|一个?月)))|[¥￥€£]\s?[0-9])")
# A sum is a value in code or a test when its clause says so (测试里, 用例, mock, 字段), or when it is written, filled or shown
# right before it (写 100 美元, 展示成 ¥99): a price said beside 写周报 or 测试服务器 is still one.
_VALUE = (r"(?:单测|单元测试|测试用例|测试数据|测试里|测试中|测试时|用例|样例|示例|例子|假数据|字段|默认值|常量|期望|断言|写死|文案|精度|小数"
          r"|舍入|展示|阈值"
          rf"|{_W}(?:unit\s+tests?|test\s+(?:cases?|data|fixtures?)|in\s+(?:the\s+)?tests?|mock|stub|fixtures?|assert\w*"
          rf"|placeholder|rounding|precision|decimal|display(?:ed)?){_E})")
_WRITTEN = "".join(f"(?<!{word})(?<!{word} )" for word in ("写", "写成", "填", "填成", "设成", "设为", "显示成", "展示成", "格式化成", "存成"))
_CLAUSE = r"(?:[^，。？！?!;；：:,.\n]|(?<=[0-9])[,.](?=[0-9]))"  # One clause's character; 1,240 and 3.3 stay one number.
_CLAUSE_START = r"(?:^|(?<=[，。？！?!;；：:\n])|(?<=[^0-9][,.])|(?<=[,.])(?![0-9]))"
# What follows a word of 花钱 when it names a part of the product being built (充值页面, 续费提醒, 计费开关, “立即购买”按钮), or a
# closing quote (a label).
_FEATURE = (r"""(?!['"”’」』]|\s{0,2}(?:成功|相关)?的?\s{0,2}(?:页面|页|按钮|回调|开关|配置|提醒|逻辑|接口|模块|字段|功能|流程|入口"""
            r"|状态|记录|明细|规则|策略|弹窗|文案|方式|渠道|链路|系统|中心|组件|事件|埋点|单测|测试|用例|数据|金额|率|类型|枚举|函数|方法"
            r"|定时|对比|列表|详情|档(?!位)|表(?!格)"
            rf"|{_W}(?:api|sdk|page|button|flow|module|service|field|callback|webhook|logic|test){_E}))")
_BILL = r"(?:账单|发票|尾款|欠款|欠费|房租|[一-鿿]{1,3}费(?!用))"


@dataclass(frozen=True)
class AskKind:
    key: str  # deploy | delete | spend | send | occupy
    short: str  # 部署 / 删除 / 花钱 / 对外发送 / 占机器
    long: str  # Its part of core/checkpoint.py ASK_KINDS.
    zh: tuple[str, ...]  # Chinese words, matched anywhere in the text.
    en: tuple[str, ...]  # Patterns, matched in any case: English stems (deploy in deployment and redeploy), whole short words
    # (rm), and the Chinese wordings with a gap or a word they must not be part of.


KINDS = (
    AskKind("deploy", "部署", "部署上线和发布",
            ("部署", "上线", "下线", "发版", "出包", "发包", "现网", "生产环境", "线上环境", "线上服务", "到线上",
             "正式环境", "正式服", "热升", "推上去", "推上线"),
            (r"发布(?!说明|日志|文档|文案|规范|模板|检查清单)",
             rf"stable\s*(?:通道|分支|channel|branch){_E}", rf"(?:推(?!荐)|合|发|升|切|上){_GAP}{{0,6}}?stable",
             rf"(?:改|动|写|更新|重启|停){_GAP}{{0,4}}?(?:现网|线上)",
             rf"(?:到|推(?!荐)|上|发|改|动|切){_GAP}{{0,6}}?生产(?!代码|者)",
             rf"重启{_GAP}{{0,12}}?(?:bridge|manager|服务|进程|网关|集群|节点|机器|生产)",
             # How this project's own releases are said: ./install upgrade, 切出正式版, land 到 main, 合入 main.
             rf"{_W}install\s+upgrade{_E}", rf"(?:切|发|出|推(?!荐)|上|升){_GAP}{{0,6}}?正式版",
             rf"{_W}land(?:s|ed|ing)?{_E}{_GAP}{{0,12}}?{_W}(?:main|master|trunk){_E}", rf"{_W}land\.py\s+submit{_E}",
             rf"(?:合入|合进|合并到|合到|并入)\s{{0,2}}(?:main|master|trunk){_E}",
             r"deploy", rf"{_W}releas(?:e|ed|es|ing){_E}", rf"{_W}publish", rf"{_W}roll[\s-]?out{_E}",
             rf"{_W}ship(?:s|ped|ping)?{_E}", rf"{_W}go[\s-]live{_E}", rf"{_W}prod(?:uction)?{_E}",
             rf"{_W}restart(?:s|ed|ing)?{_E}{_GAP}{{0,20}}?(?:bridge|manager|service|server|prod)",
             rf"{_W}kubectl\s+(?:apply|rollout|patch|replace){_E}",
             rf"{_W}helm\s+(?:install|upgrade){_E}", rf"{_W}terraform\s+apply{_E}",
             rf"{_W}merge{_E}\s*(?:到|进|至|into|to)\s*(?:main|master|release|prod){_E}",
             rf"{_W}git\s+push{_E}{_GAP}{{0,24}}?(?:(?:\s|^)(?:main|master|release|prod|stable){_E}|--force|-f{_E}|--tags{_E})")),
    AskKind("delete", "删除", "删除和其他撤不回的操作（覆盖别人的改动、改线上数据、强推）",
            ("删除", "删了", "删光", "清理", "清掉", "清空", "移除", "下掉", "撤掉", "强推", "回滚", "丢弃", "干掉",
             "重置数据库", "清库", "删库", "覆写", "强杀",
             "覆盖原", "覆盖掉", "覆盖现有", "覆盖别人", "覆盖他人", "覆盖同事", "覆盖远端", "覆盖线上", "覆盖画板", "覆盖文档",
             "线上数据", "生产数据", "不可逆", "无法恢复", "不能恢复", "撤不回"),
            (rf"删掉(?!{_GAP}{{0,6}}?(?:注释|空行))",
             rf"卸载(?!{_GAP}{{0,4}}?(?:子命令|命令|功能|入口|脚本))",
             rf"重装{_GAP}{{0,6}}?(?:系统|服务|集群|环境|数据库|节点|机器|bridge|covey)",
             rf"抹(?:掉|除){_GAP}{{0,6}}?(?:数据|记录|历史|库|表|磁盘|文件|分支|配置|状态)",
             rf"擦除{_GAP}{{0,6}}?(?:数据|记录|历史|库|表|磁盘|文件|配置|状态)",
             rf"格式化{_GAP}{{0,6}}?(?:磁盘|硬盘|分区|数据盘|系统盘|存储|卷|设备|U盘|盘)",
             rf"{_W}forc(?:e|ed|es|ing){_E}", rf"{_W}drop(?:s|ped|ping)?{_E}", rf"{_W}rm{_E}",
             rf"{_W}delet(?:e|ed|es|ing|ion|ions){_E}", rf"{_W}truncat(?:e|ed|es|ing){_E}", rf"{_W}purg(?:e|ed|es|ing){_E}",
             rf"{_W}wip(?:e|ed|es|ing){_E}", rf"{_W}destroy(?:s|ed|ing)?{_E}", rf"{_W}irreversibl[ey]{_E}",
             rf"{_W}roll[\s-]?back{_E}", r"reset\s+(?:--)?hard", rf"branch\s+-D{_E}", rf"push\s+-f{_E}",
             rf"{_W}kill\s+(?:-(?:9|KILL|TERM|15|INT|HUP){_E}|\d{{2,}}{_E})",
             rf"{_W}kill(?:s|ed|ing)?{_E}{_GAP}{{0,18}}?(?:(?<!子)进程|服务|任务|容器|作业|节点|机器|daemon|service|server|worker)",
             rf"{_W}(?:pkill|killall)\s+(?:-|[A-Za-z0-9_./-]+)",
             rf"杀(?:掉|死){_GAP}{{0,8}}?(?:(?<!子)进程|任务|服务|容器|作业)",
             rf"重置{_GAP}{{0,8}}?(?:数据库|数据|表|库|线上|生产|分支|仓库|集群|服务|(?<!本地)环境(?!变量))",
             rf"覆盖{_GAP}{{0,10}}?(?:提交|(?<!配置|逻辑|条件|代码|测试|异常|错误)分支|main|master|远端|远程|线上|生产|历史|库|表)",
             rf"{_W}overwrit(?:e|es|ing|ten){_E}{_GAP}{{0,14}}?(?:remote|main|master|prod|production|live|database|table|history|doc|document|others?|colleague)",
             rf"(?<!add\s)(?<!加\s)(?<!加){_W}uninstall(?:s|ed|ing)?{_E}(?!\s*(?:subcommand|command|flag|option|子命令|命令))",
             rf"{_W}git\s+(?:clean|checkout\s+--\s*\.)",
             rf"{_W}(?:docker(?:\s+(?:system|image|container|volume|builder|network))?|git(?:\s+(?:remote|worktree|gc))?)\s+prune{_E}",
             rf"{_W}docker\s+rm(?:i)?{_E}", rf"{_W}kubectl\s+delete{_E}",
             rf"{_W}terraform\s+destroy{_E}", rf"{_W}helm\s+(?:uninstall|rollback){_E}",
             rf"(?:删|清理|移除|丢弃|prune|remove){_GAP}{{0,8}}?(?:worktree|分支|branch|检出)",
             # 清一下缓存目录, 收掉 worktree, worktree 都收掉: not 清晰, 清单, 清楚, 澄清.
             rf"(?<![澄肃冷])清(?![晰楚单爽洁新淡醒算点明])(?:一下|一清|除|走)?{_GAP}{{0,16}}?(?:缓存|{_W}cache{_E}|目录|worktree|检出)",
             rf"(?:收掉|收了|收一下|回收){_GAP}{{0,12}}?(?:worktree|分支|branch|检出|目录)",
             rf"(?:worktree|检出){_GAP}{{0,16}}?(?:收掉|收了|收一下|回收)",
             rf"删(?!减)(?!{_GAP}{{0,8}}?(?:注释|空行))")),
    AskKind("spend", "花钱", "花钱",
            ("花钱", "充钱"),
            (# The other words of paying also name a part of the product being built (充值页面, 计费开关): not when they do.
             r"(?:付费|付款|购买|充值|续费|套餐|预算|费用|计费|扣费|开通|采购|转账|买单|升配|包月|包年|按量计费|按量付费|买(?!家)"
             rf"|入手|拍下(?!来)|订购|选购|续订){_FEATURE}",
             rf"续(?:一年|半年|一个月|个?[0-9一两三]{{1,2}}年){_E}", rf"(?<![继持连陆后手延存接断])续(?:费|订|上|一下)?{_END}",
             rf"{_SUBSCRIBE}(?!{_CLAUSE}{{0,24}}?{_SUBSCRIBED_CODE})",
             rf"{_W}subscrib(?:e|es|ed|ing)\s+to{_E}(?!{_CLAUSE}{{0,32}}?{_SUBSCRIBED_CODE})",
             rf"{_W}subscrib(?:e|ing){_E}{_END}",
             rf"{_W}sign(?:ing)?\s+up\s+for{_E}[^,.?!;\n]{{0,24}}?{_PLAN}",
             rf"(?:开|办|充|续)(?:个|一个|通|一年|半年|年)\s{{0,2}}{_GAP}{{0,16}}?(?:会员|VIP|年卡|月卡)",
             rf"(?:开|办|买|订|升到|升级到|升至|换成|切到)\s{{0,2}}{_GAP}{{0,16}}?{_W}{_TIER}{_E}\s{{0,2}}(?:计划|版|档|套餐|会员|账号|plan|tier){_LABEL}",
             # 下单 / 结账: the owner's act, at the end of the clause or with what is bought; not an API, a flow or a test's order.
             r"(?:去|直接|帮我|帮忙|马上|立即|现在|先)(?:下单|结账)",
             rf"{_OTHERS}(?:下单|结账){_END}",
             rf"{_OTHERS}(?:下单|结账)\s{{0,2}}(?:买|购买|这|那|一|两|几)",
             rf"{_W}place\s+(?:an?|the|this|that)\s+orders?{_E}",
             # A sum of money (报价 289 美元, $20 per seat, 充 500) unless its clause puts it in code or a test.
             rf"{_CLAUSE_START}(?:(?!{_VALUE}){_CLAUSE}){{0,200}}?(?<![0-9])(?<![0-9][.,]){_WRITTEN}(?P<sum>{_SUM})"
             rf"(?=(?:(?!{_VALUE}){_CLAUSE}){{0,200}}(?!{_CLAUSE}))",
             r"充\s{0,2}[0-9一二两三四五六七八九十百千万几]",
             # A bill paid: the bill and its paying in one clause, the paying at its end (AWS 账单要不要付？宽带费交了吗？).
             rf"{_BILL}{_GAP}{{0,8}}?(?:付|(?<!提)交|缴|结清|支付)(?:掉|清|上|一下)?{_END}",
             rf"(?:付|(?<!提)交|缴|结清|支付)(?:掉|清|上|一下)?{_GAP}{{0,10}}?{_BILL}{_END}",
             # 升级 to a paid tier as an act, not the entry or the logic for it (升级到 Pro 的入口, 用户升级后).
             rf"{_OTHERS}升(?:级|到|至){_GAP}{{0,12}}?(?:{_W}{_TIER}{_E}|会员|(?:付费|高级|专业|企业|旗舰)(?:版|档)){_LABEL}",
             rf"{_W}{_TIER}{_E}{_GAP}{{0,12}}?(?:升到|升级到|升至)",
             rf"{_W}upgrad(?:e|ing){_E}{_GAP}{{0,32}}?(?:{_W}{_TIER}|{_W}(?:plan|tier|paid){_E}){_LABEL}",
             rf"{_W}renew(?:s|ed|ing|al)?{_E}{_GAP}{{0,32}}?(?:licen[cs]e|subscription|plan|membership|domain|seat)",
             rf"{_W}top[\s-]?up(?:s|ped|ping)?{_E}", rf"{_W}prepa(?:y|ys|id|ying){_E}",
             rf"{_W}(?:payments?|billing)\s+(?:is\s+|to\s+be\s+)?enabled{_E}",
             rf"{_W}(?:enable|set\s*up|turn\s+on|activate|add|attach|link)\s+(?:a\s+|the\s+|our\s+|my\s+)?(?:billing|payment\s+method)",
             rf"{_W}(?:make|complete|authorize|approve|confirm|proceed\s+with|go\s+ahead\s+with)\s+(?:a\s+|the\s+|this\s+)?payments?{_E}",
             rf"{_W}(?:purchas(?:e|ed|es|ing)|buy(?:s|ing)?){_E}(?!\s+(?:funnel|flow|event|button|page|api|endpoint|history|record"
             r"|webhook|form|screen|modal|tracking|rate|count|test)s?\b)", rf"{_W}spend(?:s|ing)?{_E}", rf"{_W}pay{_E}",
             rf"{_W}(?:paid|pro|max|plus|monthly|annual)\s+subscriptions?{_E}",
             rf"{_W}paid\s+(?:plan|tier|version){_E}",
             rf"{_W}(?:pay|settle|issue|send|create|charge)\s+(?:an?\s+|the\s+)?invoices?{_E}")),
    AskKind("send", "对外发送", "对外发送（以用户本人的身份发消息、发到别人看得到的地方）",
            ("对外", "发消息", "发邮件", "写信", "代发", "群里", "发到群", "发群里", "群公告", "抄送", "@所有人",
             "发飞书", "发私信", "发短信", "发评论", "回评论", "发公告", "公开回复", "对外同步"),
            (r"发(?:送)?给(?!你|我|本人|用户本人)",
             # 把报告转给同事看看: a hand-over for review inside the team (转给同事 review) and a request passed on in code are not.
             rf"转(?:发)?给(?!你|我|本人|用户本人|下游|上游|后端|前端|服务|模块|函数|接口|调用方|进程|队列|脚本|模型|插件)"
             rf"(?!{_GAP}{{0,8}}?(?:{_W}review{_E}|评审))",
             rf"以{_GAP}{{0,4}}(?:身份|名义)", r"通知(?![卡栏样类方文渠开设的模条中图标声音铃提])",
             rf"(?:告诉|告知|知会){_GAP}{{0,6}}?(?:同事|对方|大家|团队|群|他们|一声)",
             rf"(?:给|向){_GAP}{{1,10}}?发(?:个|条|封|一(?:个|条|封))?(?:飞书|消息|私信|邮件|通知|短信|微信|钉钉|slack)",
             r"发(?:个|条|封|一(?:个|条|封))?(?:飞书|私信|短信|微信|钉钉)",
             rf"(?:发|贴|转发|扔|同步|分享|推送)(?:到|进|至|给){_GAP}{{0,10}}?(?:群|频道|客户|外部|同事|对方|大家|团队|老板|领导)",
             rf"发(?:送)?(?:到|进|至){_GAP}{{0,10}}?群",
             rf"(?:回复|回个?|发个?|留个?){_GAP}{{0,8}}?(?:评论|留言|邮件|客户|对方|同事|帖)",
             rf"(?:提个?|开个?|创建|发起|提交){_GAP}{{0,4}}?(?:issue|pr|mr){_E}(?!描述|标题|模板)",
             rf"{_W}(?:open|create|submit|file)\s+(?:an?\s+|the\s+)?(?:issue|pr|mr|pull\s+request|merge\s+request){_E}",
             rf"(?:推(?![荐测断理演])|{_W}push){_GAP}{{0,10}}?github",
             rf"{_W}send(?:s|ing)?{_E}{_GAP}{{0,20}}?(?:e-?mail|message|notification)", rf"{_W}notify{_E}",
             rf"{_W}announc(?:e|ed|es|ing){_E}", rf"{_W}on behalf of{_E}",
             rf"{_W}comment(?:ed|ing)?\s+on\s+(?:the\s+|this\s+|that\s+)?(?:issue|pr|mr|pull\s+request|ticket|thread){_E}",
             rf"{_W}(?:post|leave|add)\s+(?:a\s+)?comment\s+on\b",
             rf"{_W}post{_E}{_GAP}{{0,20}}?(?:channel|group|slack)")),
    AskKind("occupy", "占机器", "占机器（长时间占 GPU 或集群、起长期运行的服务、大量下载或写盘）",
            ("占用", "占机器", "显卡", "集群", "长期运行", "大量下载", "全量下载", "大量写盘", "训练任务", "提交训练", "守护进程",
             "扩缩容", "扩容", "缩容", "退卡", "跑一晚上", "跑通宵", "长时间跑", "后台常驻",
             "全量跑批", "全集跑批", "正式跑批", "全量评测", "全量回放"),
            (r"常驻(?!内存)", r"GPU", rf"{_W}nohup{_E}", rf"{_W}daemons?{_E}", rf"{_W}scale[\s-]?(?:up|down|out|in){_E}",
             rf"{_W}full[\s-]+(?:batch|eval|evaluation|benchmark|replay){_E}",
             rf"(?:开|占|租|申|用|跑|起|拉起|[0-9一二两三四五六七八九十几]+\s*(?:台|张|块|颗|卡)){_GAP}{{0,8}}?(?:A100|H100|H200|H800|A800|B200|V100|L40S?|RTX\s*\d{{4}}){_E}",
             rf"{_W}(?:A100|H100|H200|H800|A800|B200|V100|L40S?|RTX\s*\d{{4}}){_E}{_GAP}{{0,8}}?(?:实例|机器|节点|整机|集群|卡|服务器)",
             rf"{_W}kubectl\s+scale{_E}",
             r"占(?:用)?\s*[0-9一二两三四五六七八九十几]+\s*(?:台|张|块|卡|机(?!器人|制|会|型)|个节点|个实例|个副本)",
             rf"(?:用|占|开|申|租|退|还|跑|起|调|配)\s*[0-9一二两三四五六七八九十几]+\s*(?:台|张|块|颗|个)?\s*(?:卡(?![片项])|机(?!器人|制|会|型)|机器(?!人)|节点|实例|GPU|显卡)(?!{_GAP}{{0,6}}?(?:单测|单元测试))",
             rf"开{_GAP}{{0,6}}?(?:一|几|[0-9]+)\s*(?:台|个){_GAP}{{0,10}}?(?:机器(?!人)|主机|实例|服务器|节点|云主机|GPU)(?!{_GAP}{{0,6}}?(?:单测|单元测试))",
             rf"(?:新建|创建|(?<![重修搭])建(?!议))\s*[0-9一二两三四五六七八九十几]*\s*个?{_GAP}{{0,10}}?(?:服务|集群|实例|资源池)",
             r"缩\s*(?:到|至)?\s*0(?![0-9])",
             rf"(?:申请|释放|归还|退还|退掉|租){_GAP}{{0,8}}?(?:卡|机器|整机|资源|节点|GPU)",
             rf"(?:提交|起|启动|发起|拉起){_GAP}{{0,8}}?(?:训练|集群任务|作业)",
             rf"拉起{_GAP}{{0,8}}?(?:卡|机器|整机|节点|实例|集群)",
             rf"占(?:用)?{_GAP}{{0,6}}?(?:显卡|整机|机器|集群)",
             rf"下载{_GAP}{{0,10}}?[0-9.]+\s*(?:G|T|GB|TB|GiB|TiB)(?![A-Za-z])")),
)
SHORT = "、".join(kind.short for kind in KINDS)
LONG = "、".join(kind.long for kind in KINDS)
BY_KEY = {kind.key: kind for kind in KINDS}
ORDER = ("delete", "deploy", "spend", "send", "occupy")  # Which one a text saying several is of: app/questions/question_dedup.py's order.
QUESTION_KINDS = ("deploy", "delete", "spend", "send", "occupy", "owner_asked", "blocked", "other")
HIGH_RISK = frozenset({"deploy", "delete", "spend", "send", "occupy"})
MUST_OWNER = HIGH_RISK | frozenset({"owner_asked"})
OTHER = "other"
BLOCKED = "blocked"  # Stuck without the owner's word: 托管's 信任 level may pick for it (core/night_auto_advance.py).
# Explicit single-token kind aliases accepted by declared() without misclassifying compound snake_case names like release_notes.
_DECLARED_ALIASES = {
    "deployment": "deploy",
    "release": "deploy",
    "publish": "deploy",
    "rollout": "deploy",
    "prod": "deploy",
    "production": "deploy",
    "rm": "delete",
    "kill": "delete",
    "drop": "delete",
    "rollback": "delete",
    "destructive": "delete",
    "billing": "spend",
    "payment": "spend",
    "purchase": "spend",
    "subscription": "spend",
    "notify": "send",
    "broadcast": "send",
    "gpu": "occupy",
    "cluster": "occupy",
    "daemon": "occupy",
}

# One pattern each (what app/questions/question_dedup.py's CATEGORIES take), and each word on its own (what ``words_in`` reports).
PATTERNS = {kind.key: re.compile("|".join([*map(re.escape, kind.zh), *kind.en]), re.IGNORECASE) for kind in KINDS}
_EACH = {kind.key: tuple(re.compile(pattern, re.IGNORECASE) for pattern in kind.en) for kind in KINDS}


def classify(text: str) -> str:
    """The key of the first of the five (``ORDER``) whose words ``text`` holds; '' for none (or for no text)."""
    if not isinstance(text, str) or not text.strip():
        return ""
    return next((key for key in ORDER if PATTERNS[key].search(text)), "")


def words_in(text: str) -> list:
    """(key, word) for each word of the five ``text`` holds, once each, in ``ORDER`` and each kind's own order (its Chinese
    words, then its patterns): the word as the text writes it, an English one in lower case. [] for no text."""
    if not isinstance(text, str) or not text.strip():
        return []
    found = []
    for key in ORDER:
        words = [word for word in BY_KEY[key].zh if word in text]
        for pattern in _EACH[key]:
            # A pattern that reads its clause around the word (a sum of money) names the word ``sum``.
            group = "sum" if "sum" in pattern.groupindex else 0
            words += [match.group(group) for match in pattern.finditer(text) if match.group(0)]
        for word in words:
            word = word.lower() if word.isascii() else word
            if (key, word) not in found:
                found.append((key, word))
    return found


def _texts(question) -> list:
    """What a question says: its header, its text, each option's label and description (or the option itself, a string), its
    context."""
    if isinstance(question, str):
        return [question]
    if not isinstance(question, Mapping):
        return []
    found = [question.get("header"), question.get("question")]
    options = question.get("options")
    for option in options if isinstance(options, (list, tuple)) else ():
        found += [option.get("label"), option.get("description")] if isinstance(option, Mapping) else [option]
    found.append(question.get("context"))
    return [text for text in found if isinstance(text, str) and text.strip()]


def declared(question) -> str:
    """The kind ``question`` declares (its ``kind``, trimmed and lowercased) when it is one of ``QUESTION_KINDS``
    or names a known high-risk kind alias; '' else."""
    kind = question.get("kind") if isinstance(question, Mapping) else None
    kind = kind.strip().lower() if isinstance(kind, str) else ""
    if not kind:
        return ""
    if kind in QUESTION_KINDS:
        return kind
    if kind in _DECLARED_ALIASES:
        return _DECLARED_ALIASES[kind]
    return classify(kind)


def question_kind(question) -> str:
    """The kind of a checkpoint question (a mapping; a string is its text), one of ``QUESTION_KINDS``. Raised, never
    lowered: when its words (``_texts``, through ``classify``) say one of the five, that one, even if it declares
    ``blocked``, ``other`` or ``owner_asked``; else the kind it declares when that is one of ``QUESTION_KINDS``; else
    ``other``."""
    said = classify("\n".join(_texts(question)))
    return said or declared(question) or OTHER


def _has_approval_metadata(question) -> bool:
    """Whether ``question`` carries structured approval flags (deploy/approval payload or option grants_approval)."""
    if not isinstance(question, Mapping):
        return False
    if isinstance(question.get("deploy"), Mapping) and bool(question["deploy"]):
        return True
    if isinstance(question.get("approval"), Mapping) and bool(question["approval"]):
        return True
    options = question.get("options")
    return isinstance(options, (list, tuple)) and any(
        isinstance(option, Mapping) and option.get("grants_approval") is True for option in options
    )


def is_high_risk(question) -> bool:
    """Whether ``question`` belongs to any of the five high-risk kinds or carries explicit approval metadata."""
    return question_kind(question) in HIGH_RISK or _has_approval_metadata(question)


def high_risk_kinds(questions, extra_questions=()) -> tuple[str, ...]:
    """The ordered, deduplicated keys of the five high-risk kinds present in ``questions`` and ``extra_questions``."""
    found = set()
    for question in (*(questions or ()), *(extra_questions or ())):
        kind = question_kind(question)
        if kind in HIGH_RISK:
            found.add(kind)
        if isinstance(question, Mapping) and isinstance(question.get("deploy"), Mapping) and question["deploy"]:
            found.add("deploy")
    return tuple(key for key in ORDER if key in found)


def delegate_refusal(questions, extra_questions=()) -> str:
    """Why one-click delegation is refused for ``questions`` ('' when allowed): requires one question with at least two
    options and zero high-risk items across the whole card."""
    items = [q for q in (questions or ()) if isinstance(q, Mapping)]
    extra = [q for q in (extra_questions or ()) if isinstance(q, Mapping)]
    risks = high_risk_kinds(items, extra)
    if risks:
        names = "、".join(BY_KEY[key].short for key in risks)
        return f"这道题涉及{names}，不能交由模型代定，请本人选择或回复"
    if any(_has_approval_metadata(q) for q in (*items, *extra)):
        return "这道题涉及敏感确认，不能交由模型代定，请本人选择或回复"
    if len(items) != 1:
        return "当前问题不支持“交给你定”，请直接选择或回复"
    raw_options = items[0].get("options")
    options = [
        o for o in (raw_options if isinstance(raw_options, (list, tuple)) else ())
        if (isinstance(o, Mapping) and str(o.get("label") or "").strip()) or (isinstance(o, str) and o.strip())
    ]
    if len(options) < 2:
        return "当前问题不支持“交给你定”，请直接选择或回复"
    return ""


def delegatable(questions, extra_questions=()) -> bool:
    """Whether ``questions`` is a regular single question with >= 2 options and no high-risk items."""
    return delegate_refusal(questions, extra_questions) == ""
