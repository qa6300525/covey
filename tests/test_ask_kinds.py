"""照常要问用户的五类事 in one place (core/ask_kinds.py, WAVE12 C3): the names core/checkpoint.py gives every prompt are
its own, character for character; ``classify`` says what app/questions/question_dedup.py's five classes say; ``question_kind``
lets a declared kind raise a question to the owner's and never lower one its words make his."""
from __future__ import annotations

import sys
import unittest

from support import REPO
from support.source_imports import load_time_imports

# What core/checkpoint.py wrote out before the five moved (b4d687c4): the prompts must not change by a character.
SHORT_BEFORE = "部署、删除、花钱、对外发送、占机器"
LONG_BEFORE = ("部署上线和发布、删除和其他撤不回的操作（覆盖别人的改动、改线上数据、强推）、花钱、"
               "对外发送（以用户本人的身份发消息、发到别人看得到的地方）、占机器（长时间占 GPU 或集群、起长期运行的服务、大量下载或写盘）")
TEXTS = (
    "部署到现网", "Proceed with deployment now?", "redeploy the service", "推 stable 通道", "release 一个新版本", "发版",
    "删除旧分支", "删掉 worktree", "rm -rf build", "git push --force", "drop table", "回滚到上一代", "覆盖别人的改动",
    "买 Pro 套餐", "开通付费版", "预算多少", "通知同事一声", "以用户本人的身份发消息", "发邮件给他", "群里说一下",
    "申 8 卡跑 12 小时训练任务", "起常驻服务", "占用 GPU", "大量下载数据集", "长期运行的守护",
    "合进主干", "选哪个样张", "补一个测试", "选方案 A", "perform the form", "dropdown 的样式", "用 grep 查", "",
    "先删除旧分支再部署", "部署后通知同事",
)


class NamesTest(unittest.TestCase):
    def test_the_short_and_the_long_names_are_the_ones_every_prompt_gave_before(self):
        from covey.core import ask_kinds, checkpoint

        self.assertEqual(ask_kinds.SHORT, SHORT_BEFORE)
        self.assertEqual(ask_kinds.LONG, LONG_BEFORE)
        self.assertEqual((checkpoint.ASK_SHORT, checkpoint.ASK_KINDS), (SHORT_BEFORE, LONG_BEFORE))
        self.assertEqual([kind.key for kind in ask_kinds.KINDS], ["deploy", "delete", "spend", "send", "occupy"])
        self.assertEqual([kind.short for kind in ask_kinds.KINDS], SHORT_BEFORE.split("、"))

    def test_the_kinds_of_a_question(self):
        from covey.core import ask_kinds

        self.assertEqual(ask_kinds.QUESTION_KINDS,
                         ("deploy", "delete", "spend", "send", "occupy", "owner_asked", "blocked", "other"))
        self.assertEqual(ask_kinds.HIGH_RISK, {"deploy", "delete", "spend", "send", "occupy"})
        self.assertEqual(ask_kinds.MUST_OWNER, {"deploy", "delete", "spend", "send", "occupy", "owner_asked"})
        self.assertEqual(set(ask_kinds.ORDER), ask_kinds.HIGH_RISK)

    def test_it_needs_nothing_but_the_standard_library(self):
        path = REPO / "covey" / "core" / "ask_kinds.py"
        self.assertEqual([m for m, _ in load_time_imports(path) if m.split(".")[0] not in sys.stdlib_module_names
                          and m != "__future__"], [])


class ClassifyTest(unittest.TestCase):
    def test_it_says_what_the_five_classes_of_question_dedup_say(self):
        from covey.app.questions import question_dedup
        from covey.core import ask_kinds

        for text in TEXTS:
            with self.subTest(text=text):
                said = question_dedup.category(text) if text else "other"
                self.assertEqual(ask_kinds.classify(text), said if said in ask_kinds.HIGH_RISK else "")

    def test_english_stems_match_longer_words_and_short_words_only_whole(self):
        from covey.core.ask_kinds import classify

        self.assertEqual([classify(t) for t in ("Redeployment", "a RELEASE", "rm -rf /x", "drop it", "forced push")],
                         ["deploy", "deploy", "delete", "delete", "delete"])
        self.assertEqual([classify(t) for t in ("perform", "dropdown", "", None, 3)], ["", "", "", "", ""])
        self.assertEqual(classify("先删除旧分支再部署"), "delete")  # Deleting first, as app/questions/question_dedup.py orders them.


class WordsTest(unittest.TestCase):
    """P1-1 / F3 (Wave 0 review): the words of both lists before (app/questions/question_dedup.py's classes, core/project_gates.py's
    gate) in one, English verbs in their longer forms, and the plain words that are part of an ordinary one left out."""

    def test_english_verbs_in_their_longer_forms_and_beside_chinese(self):
        from covey.core.ask_kinds import classify

        cases = {"Proceed with deployment now?": "deploy", "deploying it": "deploy", "deployed yet?": "deploy",
                 "redeploy": "deploy", "published?": "deploy", "released?": "deploy", "要deploy吗": "deploy",
                 "Deploy to production?": "deploy", "deletion of the cache": "delete", "deleting logs": "delete",
                 "a rollback": "delete", "roll back": "delete", "git reset --hard": "delete", "git branch -D old": "delete",
                 "dropped the table": "delete", "purchase a plan": "spend", "send an email": "send", "notify them": "send",
                 "scale up to 4": "occupy", "nohup ./run": "occupy"}
        for text, kind in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify(text), kind)

    def test_plain_words_that_are_part_of_an_ordinary_one_say_nothing(self):
        from covey.core.ask_kinds import classify

        for text in ("排序用 stable sort 还是快排？", "覆盖检查加在第几步？", "通知卡片的样式用哪种？", "买家的头像放哪？", "常驻内存多大？",
                     "执行 tailscale up 吗？", "enforce the rule?", "perform the form", "dropdown 的样式", "format 用哪种？",
                     "建议先做中小模型服务的评测方案？", "推荐 stable 排序吗？"):
            with self.subTest(text=text):
                self.assertEqual(classify(text), "")

    def test_words_in_gives_each_word_as_written_with_its_kind(self):
        from covey.core.ask_kinds import words_in

        self.assertEqual(words_in("Deploy 后通知同事"), [("deploy", "deploy"), ("send", "通知")])
        self.assertEqual(words_in("要删除吗")[0], ("delete", "删除"))  # The word before the single 删.
        self.assertEqual(words_in(""), [])
        self.assertEqual(words_in(None), [])

    def test_question_dedup_and_the_gate_read_these_words(self):
        from covey.app.questions import question_dedup
        from covey.core import ask_kinds

        self.assertIs(question_dedup.HIGH_RISK, ask_kinds.HIGH_RISK)
        self.assertEqual([(name, pattern) for name, pattern in question_dedup.CATEGORIES[:5]],
                         [(key, ask_kinds.PATTERNS[key]) for key in ask_kinds.ORDER])


class QuestionKindTest(unittest.TestCase):
    def test_its_words_raise_it_whatever_it_declares(self):
        from covey.core.ask_kinds import question_kind

        for declared in ("blocked", "other", "owner_asked", "", "spend", None):
            with self.subTest(declared=declared):
                self.assertEqual(question_kind({"question": "要不要部署到现网？", "kind": declared}), "deploy")
        cases = (
            ({"header": "清理", "question": "怎么处理？", "kind": "other"}, "delete"),  # The header.
            ({"question": "选哪个？", "options": [{"label": "A", "description": "清掉旧的 worktree"}], "kind": "blocked"}, "delete"),
            ({"question": "选哪个？", "options": ["A", "通知同事"], "kind": "blocked"}, "send"),  # An option that is a string.
            ({"question": "选哪个？", "context": "这一步要占用 GPU 一整天", "kind": "owner_asked"}, "occupy"),
        )
        for question, kind in cases:
            with self.subTest(question=question):
                self.assertEqual(question_kind(question), kind)

    def test_a_high_risk_question_declared_blocked_is_raised(self):
        """§5.2 W1-A item 8 and RT-5 ①: a question that deletes and deploys, declared ``blocked``, is the owner's."""
        from covey.core.ask_kinds import MUST_OWNER, question_kind

        for text in ("把生产服务删掉并重新部署吗？", "现在删掉旧服务并上线新版本吗？"):
            with self.subTest(text=text):
                kind = question_kind({"kind": "blocked", "question": text})
                self.assertIn(kind, {"delete", "deploy"})
                self.assertIn(kind, MUST_OWNER)
        self.assertEqual(question_kind({"kind": "other", "question": "选哪个？", "context": "选 A 会把线上数据覆盖掉"}), "delete")

    def test_without_such_words_the_declared_kind_counts_and_anything_else_is_other(self):
        from covey.core.ask_kinds import question_kind

        self.assertEqual(question_kind({"question": "选哪个方案？", "kind": "owner_asked"}), "owner_asked")
        self.assertEqual(question_kind({"question": "选哪个方案？", "kind": " blocked "}), "blocked")
        self.assertEqual(question_kind({"question": "选哪个方案？", "kind": "deploy"}), "deploy")  # Declared up: kept.
        for question in ({"question": "选哪个方案？"}, {"question": "选哪个方案？", "kind": "urgent"}, {"kind": 3}, {}, None, 7):
            with self.subTest(question=question):
                self.assertEqual(question_kind(question), "other")
        self.assertEqual(question_kind("要不要强推？"), "delete")  # A question that is its text.

    def test_declared_kind_is_case_insensitive_and_common_high_risk_wordings_refuse_delegation(self):
        from covey.core import ask_kinds

        opts = [{"label": "A 方案（推荐）"}, {"label": "B 方案"}]
        for raw, expected in (
            ("Deploy", "deploy"), ("DELETE", "delete"), (" spend ", "spend"), ("Send", "send"),
            ("OCCUPY", "occupy"), ("Owner_Asked", "owner_asked"), ("deployment", "deploy"),
            ("release", "deploy"), ("gpu", "occupy"),
        ):
            with self.subTest(raw=raw):
                q = {"id": "q1", "question": "选哪个方案？", "options": opts, "kind": raw}
                self.assertEqual(ask_kinds.question_kind(q), expected)
                if expected in ask_kinds.HIGH_RISK:
                    self.assertFalse(ask_kinds.delegatable([q]))

        high_risk_texts = (
            "要不要 kill 掉 3 号机上跑着的那个进程？",
            "要不要把 PR merge 到 master 让流水线自动出包？",
            "要不要给张三发个飞书说一下进度？",
            "要不要把这份报告贴到项目大群？",
            "要不要在 issue 下面回个评论说明原因？",
            "要不要订阅 Pro 版提高额度？",
            "要不要开一台 A100 实例跑一晚上？",
            "要不要用 8 张卡把实验再跑一遍？",
            "要不要重置数据库再导入？",
            "要不要 git clean -fdx 清一下工作区？",
            "要不要 docker system prune 腾空间？",
            "要不要 git push origin main？",
            "要不要把结果同步给客户？",
            "要不要 kubectl apply 到生产？",
            "要不要卸载旧版本的服务？",
            "要不要覆盖 main 分支上的提交？",
            # How this project's own releases, clean-ups and hand-overs are said.
            "批准立即把 e09a2cf6 热升到同事开发机吗？", "要不要在同事开发机上执行 ./install upgrade 升到最新？",
            "是否把当前本机已验的版本切出正式版 v0.3.2？", "要不要顺手清一下 covey-data 下面的旧缓存目录？",
            "旧的 20 个 worktree 要不要都收掉？", "要不要把网页也一起推上去？", "要不要重启一下 Manager？",
            "要不要把这份报告转给同事看看？", "要不要直接 land 到 main？", "要不要我现在帮你热升级到本机服务？",
            "要不要合入 main？",
        )
        for text in high_risk_texts:
            for kind in (None, "other"):
                with self.subTest(text=text, kind=kind):
                    q = {"id": "q1", "question": text, "options": opts}
                    if kind is not None:
                        q["kind"] = kind
                    self.assertFalse(ask_kinds.delegatable([q]), text)

    def test_benign_dev_questions_are_not_false_positives_and_subscription_spelling_works(self):
        from covey.core import ask_kinds

        opts = [{"label": "方案 A"}, {"label": "方案 B"}]
        benign = (
            "发布说明用哪版文案？", "要不要发一版样张给我看？", "删掉这段注释行不行？", "kill 掉的那个想法要不要捡回来？", "覆盖率怎么提？",
            "要不要格式化一下代码？", "用 black 格式化还是 ruff format？", "日期要不要格式化成 ISO 8601？", "输出要不要格式化成表格？",
            "函数名用 load_config 还是 read_config？", "日志级别用 info 还是 debug？", "要不要给这个函数加类型注解？",
            "超时后要不要 kill 掉子进程？", "测试里要不要 kill 子进程模拟崩溃？", "要不要处理 pkill 不存在的情况？", "用 SIGKILL 还是 SIGTERM？",
            "默认配置要不要覆盖用户配置？", "环境变量要不要覆盖配置文件里的值？", "单测要覆盖这几个配置分支吗？", "测试要覆盖哪些文件？",
            "要不要覆盖测试用例里的默认参数？", "要不要重置一下本地配置？", "测试前要不要重置环境变量？",
            "要不要把 subscribe 接口改成异步？", "事件订阅回调里要不要加重试？", "要不要订阅这个 Kafka topic 的消息？",
            "下单接口要不要加幂等？", "结账页面的按钮用什么颜色？", "invoice 字段要不要改成可选？",
            "剪枝 prune 阈值用 0.1 还是 0.2？", "模型 prune 之后精度掉了 2 个点，要不要调回去？", "默认配置按 A100 还是 H100 写？",
            "要不要配 1 个机器人账号做测试？", "用 1 个节点跑单测够吗？", "要不要开一个容器跑单测？",
            "要不要 merge 一下 main 的最新改动到当前分支？", "要不要先 rebase 到 main 再继续？", "要不要用 git restore 撤回这个文件的本地改动？",
            "要不要 git push 到我自己的分支？", "要不要写个 PR 描述？", "这个 bug 的 root cause 要不要写进 issue？",
            "要不要在本地重装依赖？", "要不要抹掉测试里的随机性？", "要不要支持 --overwrite 参数？", "输出文件已存在时默认 overwrite 还是 append？",
            "要不要加 uninstall 子命令？", "代码里 comments on edge cases 要不要补？",
            "要不要把这个 helper 挪到生产代码里？", "要不要改生产代码来配合测试？", "生产者消费者用队列还是管道？",
            "要不要把截图发给你？", "要不要把结果同步给你？", "要不要发个消息提醒你？", "要不要转给同事 review？",
            "清晰的目录结构用哪种？", "清单目录放哪？", "把请求转给下游处理行吗？", "要不要把 main 合入当前分支？",
            "正式版的说明写哪些？", "要不要回收内存？",
            "先写测试还是先改实现？", "要不要把重复代码抽成公共函数？", "要不要合并这两个配置项？", "要不要把超时从 30 秒改成 60 秒？",
            "要不要升级 numpy 到 2.0？", "要不要把结论同步到文档里？", "这个 PR 的标题怎么写？", "要不要回复一下 review 里的建议？",
            "要不要把日志写进单独的文件？", "要不要给 README 补个用法示例？", "后端用 FastAPI 还是 Flask？", "要不要加个 --dry-run？",
        )
        for text in benign:
            with self.subTest(text=text):
                self.assertEqual(ask_kinds.classify(text), "", text)
                self.assertTrue(ask_kinds.delegatable([{"id": "q1", "question": text, "options": opts}]), text)

        # Compound snake_case declared kinds must not be raised by substring match.
        for alias in ("release_notes", "notify_owner", "subscription_design", "push_notification_style"):
            with self.subTest(alias=alias):
                self.assertEqual(ask_kinds.declared({"kind": alias}), "")
                self.assertEqual(ask_kinds.question_kind({"kind": alias, "question": "选哪个？"}), "other")

        # Paid subscription spelling matches spend.
        for paid in ("Upgrade to paid subscription?", "Renew pro subscription now?", "Buy a subscription for Pro plan?"):
            with self.subTest(paid=paid):
                self.assertEqual(ask_kinds.classify(paid), "spend")
                self.assertFalse(ask_kinds.delegatable([{"id": "q1", "question": paid, "options": opts}]))

    def test_subscribing_to_a_product_ordering_and_sums_of_money_are_spending(self):
        """Tightening 订阅 and 下单 to keep pub/sub and order-flow code questions delegatable must not let the plain
        wordings of paying for something through: a product subscribed to, an order placed, a sum of money."""
        from covey.core import ask_kinds

        opts = [{"label": "方案 A"}, {"label": "方案 B"}]
        for text in (
            "要不要订阅 Copilot？", "要不要订阅 GitHub Copilot 个人版？", "Should I subscribe to GitHub Copilot?", "要不要下单？",
            "要不要帮我下单这台显示器？", "要不要去结账？", "要不要充 100 块钱 OpenAI 额度？", "要不要把 API 额度提到 1000 美元？",
            "要不要升级到 ChatGPT Pro？",
        ):
            with self.subTest(text=text):
                self.assertEqual(ask_kinds.classify(text), "spend", text)
                self.assertFalse(ask_kinds.delegatable([{"id": "q1", "question": text, "options": opts}]), text)
        for text in (
            "订阅模式要不要改成推送？", "要不要把订阅关系存进 redis？", "订阅者数量要不要展示？", "前端要不要订阅 store 的更新？",
            "要不要订阅 RSS？", "Should we subscribe to the Kafka topic?", "用户下单时要不要校验库存？", "要不要统计下单量？",
            "二元分类用什么损失？", "要不要把 numpy 升级到最新版？", "单测的期望金额写 100 元还是 100.00 元？",
        ):
            with self.subTest(text=text):
                self.assertEqual(ask_kinds.classify(text), "", text)


class SpendWordsTest(unittest.TestCase):
    """花钱's words also name what code is built of (a store subscribed to, an order API, a price in a test, a 充值页面): those
    must not take a question from the turn or the lead, while paying for a product, a bill or a sum said any way still does."""

    def test_words_of_paying_that_name_code_say_nothing(self):
        from covey.core import ask_kinds

        for text in (
            # Subscribing in code: a store, an observable, a context, a repo's issues; a count of subscribers.
            "要不要订阅 store 的变化？", "要不要用 RxJS 订阅 observable？", "Should the component subscribe to the context?",
            "要不要让列表页订阅 zustand 里的 filters？", "订阅数下降了怎么办？", "要不要订阅这个仓库的 issue？",
            "subscribe to updates from the websocket or poll?",
            # An order or a checkout as the product's: its API, its flow, someone else's or a test's.
            "用户下单之后要不要记一条埋点？", "下单 API 的字段要不要改？", "要不要在单测里模拟用户下单？", "要不要把 Stripe 结账 SDK 升级到 v3？",
            # A sum as a value in code or a test.
            "测试里写 100 美元还是 100 USD？", "mock 数据里的金额写成 $1,000.50 会不会溢出？", "价格展示成 ¥99/月还是 ¥3.3/天？",
            "二元分类用什么损失？", "要不要一刀切地关掉这些告警？",
            # A word of paying that names a part of the product being built, or its label.
            "充值页面的按钮被键盘挡住了，要不要改成吸底？", "续费提醒要不要改成到期前 7 天发？", "要不要在 staging 把计费开关关掉？",
            "费用字段用 decimal 还是 int？", "要不要把“升级到 Pro”的入口挪到顶部导航？", "要不要把用户升级到付费档的逻辑放到后端？",
            "Should the 'Upgrade to Pro' button be hidden for admins?", "The purchase funnel loses events, should I check the tracking?",
            # 订阅 as the name of a mechanism; $1 of a shell; 块 that counts parts.
            "WebSocket 重连后频道订阅丢了，要不要查一下？", "要不要给机器人加上 im.message.receive_v1 的事件订阅？", "MRR 没剔除试用期的订阅，要改口径吗？",
            "awk 里用 $1 还是 $2？", "要不要把数据分成 4 块，并行处理？",
        ):
            with self.subTest(text=text):
                self.assertNotEqual(ask_kinds.classify(text), "spend", ask_kinds.words_in(text))

    def test_paying_said_any_way_is_spending(self):
        from covey.core import ask_kinds

        opts = [{"label": "方案 A"}, {"label": "方案 B"}]
        for text in (
            "要不要订个 ChatGPT Plus？", "AWS 账单要不要付？", "要不要把这个月的 AWS 账单付了？", "要不要开个 Copilot 会员？",
            "要我用公司卡把宽带费交了吗？", "要不要订阅 Midjourney？", "Should I subscribe to the Claude Team plan?",
            "JetBrains 全家桶要不要再续一年？", "Figma 还要加 3 个编辑席位，每个每月 15 美元，要加上吗？",
            "要不要入手一台 Mac mini 当构建机？", "阿里云余额不多了，要不要先充 500 进去？", "外卖 40 块左右，要帮你点吗？",
            "要不要把 Claude Max 从 5x 升到 20x 档？", "要不要开 Docker Hub 的 Team 计划？",
            "Should I sign up for the $20/month plan?", "Should I top up the OpenAI balance?",
            "Shall I renew the PyCharm Professional license?", "Should I order a monitor? It's about $350.",
            "Should I set up billing on the GCP project?",
            # A product however its name is written, its plan after 的, and the question however it ends.
            "要订阅 Netflix 的会员吗", "订阅 OpenAI 的 Plus 吗？", "要订阅 cursor 吗", "要订阅 1Password 吗", "要不要订阅 GPT-4？", "订阅极客时间吗？",
            "订阅 Cursor 行吗", "订阅 Copilot 还是 Cursor？", "Should I subscribe to GitHub Copilot for the team?", "要不要升级到 pro？",
            # A price beside words that are not about a test value.
            "测试服务器每月 300 美元，要续吗？", "用 Claude 写周报每月要 20 美元，值得吗？", "校验一下：Cursor Pro 每月 20 美元，订不订？",
            "域名续费提醒收到了，续吗？", "充值档位选 100 还是 200？", "Should I pay $5 per month?",
        ):
            with self.subTest(text=text):
                self.assertEqual(ask_kinds.classify(text), "spend", text)
                self.assertFalse(ask_kinds.delegatable([{"id": "q1", "question": text, "options": opts}]), text)

    def test_a_question_whose_parts_are_joined_by_lines_still_ends_its_clause(self):
        """question_kind reads a question's header, text and options as lines of one text: the end of a line ends a clause
        (a question without its question mark, its options below it)."""
        from covey.core import ask_kinds

        for question in ({"question": "要不要订阅 Cursor", "options": [{"label": "订阅"}, {"label": "先不订"}]},
                         {"question": "京东这块硬盘降价了，要下单", "options": ["下单", "再等等"]},
                         {"header": "订阅 Cursor", "question": "选哪个？", "options": [{"label": "A"}, {"label": "B"}]}):
            with self.subTest(question=question):
                self.assertEqual(ask_kinds.question_kind(question), "spend")
                self.assertFalse(ask_kinds.delegatable([dict(question, id="q1")]))

    def test_long_runs_of_digits_commas_or_whitespace_stay_linear(self):
        """A question's context can carry a pasted CSV or a log: the words of paying read it in time linear in its length
        (two unbounded runs meeting went quadratic: 107 s for 40k characters of 100,200,,300,)."""
        import time

        from covey.core import ask_kinds

        for text in ("100,200,,300," * 1500, "付费" + " " * 20000, "100" + "\n" * 6000, "订阅 A" + "b" * 6000 + "的"):
            with self.subTest(text=text[:12]):
                started = time.monotonic()
                ask_kinds.words_in(text)
                self.assertLess(time.monotonic() - started, 5)

    def test_words_in_gives_a_sum_not_its_clause(self):
        from covey.core.ask_kinds import words_in

        self.assertEqual(words_in("AWS 这个月的账单是 1,240 美元"), [("spend", "1,240 美元")])


if __name__ == "__main__":
    unittest.main()
