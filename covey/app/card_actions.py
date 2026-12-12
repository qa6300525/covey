"""Task-card button kinds the unified bot accepts, in one table.

A click whose ``kind`` is missing here is dropped as a retired card (baa4a7b lost
clicks that way), so a new button kind is added here first, with the BridgeApp component method
that takes it (``handler``: app/app.py dispatches a topic's click by it). Launch forms,
pickers, the workspace manager, 换配置 (app/launch/harness_switch.py) and 回退
(app/launch/rewind.py) are matched before this table and are not in it. The 代答设置 card's kinds, the
重新发送 card's, the 代发草稿 card's, the 批量换配置 card's, an answer card's 采纳, 手上的事's
这些都不用回答了, 飞书应用待补's, the welcome card's, a group's menu card and the shared session's control are here but never reach a task, so
they name no handler: the Bridge handles them before topic routing (app/proxy/proxy_panel.py, app/proxy/proxy_resend.py,
app/proxy/owner_send.py, app/butler/batch_switch.py, app/memory/memory_collect.py,
app/panels/overview.py, app/panels/digest.py, app/panels/app_setup.py, app/panels/welcome.py, app/panels/group_menu.py, app/collab/collab_cards.py, app/web/web_login.py). The enabled extensions' kinds (core/extensions.py CARD_KINDS) are
added below, bot_only, their features claiming the clicks.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from covey.cards.launch_config import SUBMIT_PREFIX
from covey.cards.batch_switch import LABELS as batch_labels
from covey.cards import first_import as import_cards
from covey.cards.project_proposal import LABELS as tidy_labels
from covey.cards.topic_promote import LABELS as promote_labels
from covey.cards.quick_ask import LABELS as quick_labels
from covey.core import extensions


@dataclass(frozen=True)
class CardAction:
    label: str  # Names the action in the "…未完成" reply.
    bot_only: bool = False  # Starts a new job, or acts on the bot's own schedule: never forwarded to a task runner.
    handler: str = ""  # "component.method" of the BridgeApp that takes a topic's click; "" before topic routing.


# A component method takes (ctx, event) and returns True once it has taken the click.
QUESTIONS = "interaction.interaction_action"  # Answers, questions' states, supplements, held notes, old pages.
ARTIFACTS = "artifacts.artifact_action"
RETIRED = "controls.retired_action"  # A button taken off the cards, on a card sent before: what replaces it.
RETRIES = "controls.task_action"


ACTIONS = {
    "bridge_job_stop": CardAction("停止任务", handler="controls.stop_action"),
    "bridge_job_retry": CardAction("重试任务", bot_only=True, handler=RETRIES),
    "bridge_job_retry_cancel": CardAction("停止自动重试", bot_only=True, handler=RETRIES),
    # A task that did not succeed (core/failure.py): a read-only turn that looks into why, and the same in smaller
    # steps. Each queues a turn of the topic.
    "bridge_job_diagnose": CardAction("看原因", bot_only=True, handler="submission.follow_up"),
    "bridge_job_split": CardAction("拆小再试", bot_only=True, handler="submission.follow_up"),
    # 复制诊断 beside 看原因 (app/turns/diag_summary.py): the Bridge replies in the topic with the turn's diagnosis block; it starts
    # no task, and the turn's runner may be gone.
    "bridge_job_report": CardAction("复制诊断", bot_only=True, handler="diag_summary.copy_action"),
    # 用备用模型接着做 (cards/recovery.py BACKUP_KIND, the 备用池): the topic switched to its backup model and the turn queued there.
    "bridge_job_backup": CardAction("用备用模型接着做", bot_only=True, handler="worker_failover.backup_action"),
    "bridge_fork": CardAction("侧聊或分叉", bot_only=True, handler=RETIRED),  # Off the cards.
    "bridge_compact": CardAction("压缩上下文", bot_only=True, handler=RETIRED),  # Off the cards as well.
    "bridge_turn_export": CardAction("下载请求与结果", bot_only=True, handler=RETIRED),  # Off the cards (T813).
    # 看看 under the status line of a turn that may be stuck (cards/task_status.py LOOK_KIND): the Bridge looks at the task
    # runner from outside (app/turns/stuck_check.py), so never forwarded to it; it starts no task.
    "bridge_job_look": CardAction("看看卡住的任务", bot_only=True, handler="stuck_check.look_action"),
    "bridge_steer": CardAction("补充", handler=QUESTIONS),
    # The 派发卡's buttons (cards/dispatch_card.py): a topic's click like the job's own, not bot_only: with a task
    # process alive the click goes to it (it carries the job's id), as 补充 and 停止 on the task card do.
    "bridge_dispatch_steer": CardAction("补充派出去的任务", handler="steering.dispatch_steer"),
    "bridge_dispatch_stop": CardAction("停止派出去的任务", handler="controls.dispatch_stop"),
    # 不对 on the memory lines of an answer card (cards/answer_card.py memory_element, COVEY_MEMORY=1): takes a line back, starts no task.
    "bridge_memory_wrong": CardAction("撤销刚记下的记忆", handler="controls.memory_wrong"),  # COVEY_MEMORY=1: starts no task.
    # 让 Covey 30 分钟后回看 under an ordinary topic's answer (taken off the cards, T898): a click on an older card says where.
    "bridge_revisit_hint": CardAction("让 Covey 30 分钟后回看", bot_only=True, handler=RETIRED),
    # The 专项卡's buttons (cards/project_card.py): the card's message routes to the project's lead topic, so a click is
    # that topic's. 发消息 (bridge_project_steer) opens the top-level direct-talk form whether the lead runs or sits idle;
    # panel-level 找负责人 (bridge_project_talk / bridge_project_talk_send) is handled before topic routing (app/project/project_talk.py).
    "bridge_project_steer": CardAction("给专项负责人发消息", handler="steering.project_steer"),
    "bridge_project_talk": CardAction("找专项负责人"),
    "bridge_project_talk_send": CardAction("发给专项负责人", bot_only=True),
    "bridge_project_picker_send": CardAction("从选人卡发给负责人", bot_only=True),
    "bridge_project_pick_send": CardAction("确认发给专项负责人", bot_only=True),
    "bridge_project_stop": CardAction("停止专项", handler="controls.project_stop"),
    "bridge_project_stop_turn": CardAction("停负责人这一轮", handler="controls.project_stop_turn"),
    "bridge_project_downgrade": CardAction("不要专项", handler="controls.project_downgrade"),
    "bridge_project_lib_del": CardAction("删专项资料", handler="controls.project_lib_del"),
    # 撤销 on the line a turned back project's card became: the owner's own click brings the project back (app/project/project_clicks.py
    # undo_downgrade); the record changes in the click, the rest follows it. The card's message belongs to the topic the project grew
    # from by then. Starts no task.
    "bridge_project_undo": CardAction("撤销不要专项", handler="controls.project_undo"),
    # 不对 on a row of the 分流记录 and its form's 提交纠正 (taken off the cards, T898): a click on an older card says where.
    "bridge_project_triage_wrong": CardAction("纠正分流", bot_only=True, handler=RETIRED),
    "bridge_project_triage_fix": CardAction("提交纠正", bot_only=True, handler=RETIRED),
    # The pause card's buttons (COVEY_PROJECT_ASK=1, cards/project_card.py ask_card): 继续 and 收尾 start the project again and
    # wake its lead (a turn of the bot's own schedule: bot_only, never forwarded to a task runner); 停 stops tasks as
    # 停止专项 does, which is not bot_only. The value names a project like the 专项卡's.
    "bridge_project_ask_continue": CardAction("专项停住后继续", bot_only=True, handler="controls.project_ask"),
    "bridge_project_ask_finish": CardAction("专项停住后收尾", bot_only=True, handler="controls.project_ask"),
    "bridge_project_ask_stop": CardAction("专项停住后停下", handler="controls.project_ask"),
    "bridge_steer_status": CardAction("检查送达状态", handler=QUESTIONS),
    "bridge_steer_requeue": CardAction("重新排队执行", bot_only=True, handler=QUESTIONS),
    "bridge_steer_withdraw": CardAction("撤回补充", handler=QUESTIONS),
    "bridge_steer_interrupt": CardAction("打断命令读补充", handler=QUESTIONS),
    "bridge_note": CardAction("处理暂存消息", bot_only=True, handler=QUESTIONS),
    "bridge_question": CardAction("提交回答", handler=QUESTIONS),
    # 只发补充说明 and 先问一句 on a card sent before T631, which merged them into 提交回答: each sends the 补充说明 with every
    # question 不回答此题, as 提交回答 with only a 补充说明 does (app/clicks/interaction.py skip_all). Handled by the Bridge, which
    # hands the answer on to a runner that still waits for it (forward_answer); bot_only: it queues a follow-up task.
    "bridge_question_skip": CardAction("只发补充说明", bot_only=True, handler=QUESTIONS),
    "bridge_question_ask": CardAction("先问一句", bot_only=True, handler=QUESTIONS),
    # 不处理 and its 撤销 (T604 #15): the question set aside or open again; nothing is sent, no task starts.
    "bridge_question_set_aside": CardAction("不处理", handler=QUESTIONS),
    "bridge_question_restore": CardAction("撤销不处理", handler=QUESTIONS),
    "bridge_question_delegate": CardAction("交给你定", handler=QUESTIONS),
    "bridge_question_hold_auto": CardAction("暂停夜间自动推进", bot_only=True, handler=QUESTIONS),
    "bridge_question_stop_auto": CardAction("停止夜间自动推进续跑", bot_only=True, handler="controls.auto_advance_action"),
    "bridge_question_override_auto": CardAction("改选夜间自动推进项", bot_only=True, handler="controls.auto_advance_action"),
    "bridge_question_resume": CardAction("核查已保存回答", handler=QUESTIONS),
    "bridge_question_status": CardAction("查看回答状态", handler=QUESTIONS),
    "bridge_trace": CardAction("查看执行过程", handler=QUESTIONS),
    "bridge_artifact_send": CardAction("发送产物", handler=ARTIFACTS),
    "bridge_artifact_page": CardAction("查看产物", handler=ARTIFACTS),
    "bridge_artifact_upload": CardAction("上传产物", handler=ARTIFACTS),
    "bridge_proxy_enable": CardAction("开启代答"),
    "bridge_proxy_disable": CardAction("关闭代答"),
    "bridge_proxy_harness": CardAction("选择代答 Harness"),
    "bridge_proxy_provider": CardAction("选择代答供应商"),
    "bridge_proxy_tier_model": CardAction("选择代答模型"),
    "bridge_proxy_tier_budget": CardAction("选择代答思考预算"),
    "bridge_proxy_model": CardAction("选择代答模型"),  # The select of a card drawn before the rows.
    "bridge_proxy_budget": CardAction("选择代答思考预算"),
    "bridge_proxy_find": CardAction("查找联系人"),
    "bridge_proxy_add": CardAction("加入白名单"),
    "bridge_proxy_add_all": CardAction("全部添加"),
    "bridge_proxy_members": CardAction("读取群成员"),
    "bridge_proxy_members_add": CardAction("添加群成员"),
    "bridge_proxy_members_cancel": CardAction("取消添加群成员"),
    "bridge_proxy_pause": CardAction("暂停代答"),
    "bridge_proxy_resume": CardAction("恢复代答"),
    "bridge_proxy_remove": CardAction("移出白名单"),
    "bridge_proxy_source_pause": CardAction("暂停群成员代答"),
    "bridge_proxy_source_resume": CardAction("恢复群成员代答"),
    "bridge_proxy_source_remove": CardAction("移出群成员"),
    "bridge_proxy_source_open": CardAction("逐个管理群成员"),
    "bridge_proxy_page": CardAction("翻页"),
    "bridge_proxy_login": CardAction("网页端登录"),
    "bridge_proxy_refresh": CardAction("刷新代答"),
    "bridge_proxy_resend": CardAction("重新发送代答"),
    "bridge_proxy_suggest": CardAction("按建议回复"),  # The 重新发送 card of a turn that would not answer (U5).
    # The 代发草稿 card (app/proxy/owner_send.py): a topic's message the owner sends as themselves once they confirm it.
    "bridge_owner_send": CardAction("以你的身份发送"),
    "bridge_owner_send_drop": CardAction("不发代发草稿"),
    "bridge_owner_send_pick": CardAction("选代发收件人"),
    "bridge_owner_send_ask": CardAction("先问话题一句"),  # T604 #13: a question about the draft, which stays as it is.
    # 采纳 under an answer card's line that waits in 待审核 (cards/answer_card.py MEMORY_ACCEPT_KIND, the value carries ``job_id``):
    # handled before topic routing (app/memory/memory_collect.py AcceptLine). Without ``job_id`` it is the retired 设置 card's.
    "bridge_memory_pin": CardAction("采纳待审核的记忆"),
    # 手上的事's line of old questions (cards/overview.py DISMISS): only the board's record changes.
    "bridge_overview_dismiss": CardAction("撤下看板"),
    # 撤销 on the line 不管了 leaves (cards/overview.py UNDO): the board's record changes back (app/panels/overview.py Overview.undo).
    "bridge_overview_undismiss": CardAction("撤销撤下看板"),
    # The 看板's 刷新 (cards/board.py KINDS): the Bridge redraws the card (app/panels/digest.py Digest.claim).
    "bridge_board_refresh": CardAction("刷新看板"),
    # 去看板 under a question the owner settled (cards/board.py OPEN_KIND): a new 看板 card (app/panels/digest.py Digest.claim).
    "bridge_board_open": CardAction("打开看板"),
    # The 看板's small buttons taken off the rows (cards/board.py RETIRED_KINDS, T898): like the other board kinds the Bridge takes
    # them before topic routing (no handler: a 看板 card belongs to no topic), says where to do it from RETIRED_TEXT and redraws the
    # card (app/panels/digest.py Digest.claim, ``retired_click``); nothing is done.
    "bridge_board_seen": CardAction("记为看过", bot_only=True),
    "bridge_board_revisit_cancel": CardAction("取消到点回来看", bot_only=True),
    "bridge_board_project_go": CardAction("在看板上继续专项", bot_only=True),
    "bridge_board_recover": CardAction("在看板上检查并继续", bot_only=True),
    # 整理记忆 on the evening digest (cards/digest.py MEMORY_KIND, COVEY_MEMORY on): 撤销 puts the lines it put away back;
    # an older card's 确认长期 and 不对 are answered in words (app/panels/digest.py memory_click, app/memory/memory_tidy.py decide).
    "bridge_digest_memory": CardAction("撤销汇总里的整理记忆"),
    # 话题 worktree on the evening digest (cards/digest.py WORKTREE_KIND): 清掉 removes the topic worktrees the card listed that
    # still may go, without --force, branches kept (app/panels/digest.py worktree_click, worktrees_cleaned).
    "bridge_digest_worktrees": CardAction("清掉汇总里列出的话题 worktree"),
    # 飞书应用待补 (cards/app_setup.py): the owner's, in the private chat (app/panels/app_setup.py).
    "bridge_app_setup": CardAction("补齐飞书应用配置"),
    "bridge_app_setup_skip": CardAction("先不补飞书应用配置"),
    # 发这句 on the welcome card (cards/welcome.py KIND): the owner's, taken before topic routing (app/panels/welcome.py); bot_only:
    # its example becomes a message of the owner's, which starts a task.
    "bridge_welcome_try": CardAction("发欢迎卡上的示例", bot_only=True),
    # 允许 / 不是我 on the 网页登录确认 card (cards/web_login.py, COVEY_WEB=1 with a self-hosted page): the owner's, taken before topic
    # routing (app/web/web_login.py); starts no task, only tells the page.
    "bridge_web_login_allow": CardAction("允许网页登录"),
    "bridge_web_login_deny": CardAction("拒绝网页登录"),
    # The menu card of a group with a butler (app/panels/group_menu.py KIND).
    "bridge_group_menu": CardAction("群里的菜单"),
    # 停止这次协作 on the 协作卡 (cards/collab_card.py KIND, COVEY_COLLAB=1): the owner's, taken before topic routing
    # (app/collab/collab_cards.py claim); it stops the collaboration's asks and starts no task.
    "bridge_collab_stop": CardAction("停止这次协作"),
    # 讨论聊天室实况卡（cards/council_card.py）：串内决断与停止按钮，由 app/council_cards.py 认领。
    "bridge_council_decide": CardAction("请主模型决断", bot_only=True),
    "bridge_council_stop": CardAction("停止讨论"),
    # A click on the text of a fold under a relay (cards/review.py reply_shown): closes it (app/clicks/fold_close.py); starts no task.
    "bridge_fold_close": CardAction("收起折叠的内容"),
    # A figure's state button (cards/rich_body.py figure): shows that state's picture (app/clicks/figure_flip.py); starts no task.
    "bridge_figure": CardAction("换图解的一档"),
    # A choice on a ui block's input (cards/ui_card.py): the block worked out at it (app/clicks/ui_input.py); starts no task.
    "bridge_ui": CardAction("改交互界面的输入"),
}
# 整理专项's cards (cards/project_proposal.py KINDS, COVEY_PROJECT_TIDY): the proposal card, its rename form, the 整理专项 card,
# 移出 on a topic's card and the 看板's 整理专项. The Bridge takes them before topic routing (app/project/project_tidy.py claim).
ACTIONS.update({kind: CardAction(label) for kind, label in tidy_labels.items()})
# 转成专项提醒's card (cards/topic_promote.py KINDS, COVEY_PROJECT_NUDGE): 转成专项 and 不管了, the Bridge's before topic routing
# (app/project/topic_promote.py claim); 转成专项 makes a project, as 建专项 does, and starts no task of the topic.
ACTIONS.update({kind: CardAction(label) for kind, label in promote_labels.items()})
# 交给它补充 on 忙时快问's card (cards/quick_ask.py KINDS, COVEY_QUICK_ASK with 协作 on): the Bridge's before topic routing
# (app/steer/quick_ask.py claim); the owner's message goes on as it would have (a 补充, else the topic's next turn).
ACTIONS.update({kind: CardAction(label) for kind, label in quick_labels.items()})
# The 批量换配置 card (app/butler/batch_switch.py): 确认更换, 取消, 再试没换的, the Bridge's before topic routing (PANELS).
ACTIONS.update({kind: CardAction(label) for kind, label in batch_labels.items()})
# The 首次导入 card (app/panels/first_import.py): 全部导入 and 接着做 send messages the butler takes as the owner's (bot_only),
# 先不导 and 撤销已导入的 do not; all the Bridge's, before topic routing (PANELS).
ACTIONS.update({kind: CardAction(label, bot_only=kind in (import_cards.ALL, import_cards.RESUME))
                for kind, label in import_cards.LABELS.items()})
ACTIONS.update({kind: CardAction(label, bot_only=True) for kind, label in extensions.card_kinds().items()})
BOT_ONLY = frozenset(kind for kind, action in ACTIONS.items() if action.bot_only)
# What a click on a retired button gets instead (app/clicks/task_controls.py retired_action).
RETIRED_TEXT = {
    "bridge_fork": "💬 侧聊和 🔀 分叉已下线：要从这个话题分出新话题，在私聊里跟管家说。",
    "bridge_compact": "压缩上下文已下线：会话快到模型窗口时，Claude Code 会自己压缩。",
    "bridge_turn_export": "📥 下载请求与结果已下线，这次点击没有打包任何东西。",
    "bridge_revisit_hint": "「让 Covey 30 分钟后回看」已下线，没有设回看：想让它过一会儿回来看，在这个话题里直接跟 Covey 说。",
    "bridge_board_seen": "看板上的「记为看过」已下线，没有记任何东西：点进话题看一眼就算看过，或在网页上记为看过。",
    "bridge_board_revisit_cancel": "看板上的「取消到点回来看」已下线，没有取消：想取消，到网页上取消，或跟管家说停掉那个话题。",
    "bridge_board_project_go": "看板上的「继续专项」已下线，没有继续：到专项卡（专项话题里那张）上点「继续」。",
    "bridge_board_recover": "看板上的「检查并继续」已下线，没有重试：到那个话题的任务卡上点「检查并继续」或「现在重试」。",
    "bridge_project_triage_wrong": "分流记录里的「不对」已下线，没有改任何东西：要纠正负责人替你答的，到那个专项话题里直接说。",
    "bridge_project_triage_fix": "分流记录里的「不对」已下线，这次提交没有生效：要纠正负责人替你答的，到那个专项话题里直接说。",
}
# A click whose record is not of the shape this release writes (旧卡统一回已失效): a launch form published as two cards or
# before schema 3 (app/launch/launch.py stale_form), a 换配置 form from before its workspace select (cards/switch_form.py
# stale_form), a 代答设置 card's view from before lookups of several names (app/proxy/proxy_panel.py stale_view), a task card's
# page control from before one page (app/clicks/interaction.py) or a button on the task card of a removed Harness's job
# (app/clicks/card_routing.py job_route). It gets STALE_TEXT alone, under the card (``tell_stale``): nothing is done, nothing is
# started, the card stays as it is. Not a button taken off the cards (RETIRED_TEXT) nor a feature taken out (MOVED_CARDS).
STALE_TEXT = "这张卡已失效，请重新发起。"


class StaleCard(ValueError):
    """A topic's click handler found its record not of the current shape: app/app.py card_action_failed says STALE_TEXT alone
    (``tell_stale``), not "…未完成：…"."""

    def __init__(self):
        super().__init__(STALE_TEXT)


def tell_stale(messenger, profile, event, voice) -> None:
    """STALE_TEXT as a reply to the clicked card (in its thread when it is in one), once per click: keyed by the click's
    event, so a replayed one says nothing more. Nothing else: no record or card is written."""
    message, chat = str(event.get("message_id") or ""), str(event.get("chat_id") or "")
    if message and chat:
        messenger.send_message(profile, chat, STALE_TEXT, voice.key("stale-card", str(event.get("event_id") or message)),
                               reply_to_message_id=message, voice=voice)


# compat: cards sent by a feature that was taken out: (kind, the prefix of its forms' button names) -> what a click gets
# (a card kind not in ACTIONS is otherwise dropped without a word). Paseo (covey_paseo) was taken out.
MOVED_CARDS = {("bridge_paseo", "bridge_paseo_"): "Paseo 已下线，卡片上的操作没有执行。"}
# 以后这类按推荐走 under a question card and its own card's 记下 / 改一下 / 不管了 were taken out (T631): the question is answered on
# its card; the principles it recorded stay.
MOVED_CARDS.update({(kind, "standing_"): "“以后这类按推荐走”已下线，没有记原则，也没有回答；在问题卡上直接回答。" for kind in (
    "bridge_question_standing", "bridge_standing_save", "bridge_standing_edit", "bridge_standing_cancel")})
# 独立复核 was taken out (T937, docs/legacy.md): its button under an answer card's 输入/输出 lines and a 做完了 relay's, and its
# rows on the 设置 card's 配置 (main-thread.json ``review``, kept unread). A click on an older card opens nothing, changes nothing.
REVIEW_KINDS = ("bridge_review_open", "bridge_main_review_harness", "bridge_main_review_provider", "bridge_main_review_model",
                "bridge_main_review_effort")
REVIEW_RETIRED = "独立复核已下线，这次点击没有开话题，也没有改设置；想换个模型看看一轮的改动，跟管家说一声。"
MOVED_CARDS.update({(kind, kind): REVIEW_RETIRED for kind in REVIEW_KINDS})
# 敏感词脱敏 was taken out (T947, docs/legacy.md): the 设置 card's 脱敏 tab and its buttons (the retired 敏感词看板's 换口令
# too), the 脱敏 rows of its 配置 and 新话题 pages, and the 脱敏 row of a launch card and of a 换配置 card (matched before this
# table once, app/launch/model_picker.py and app/launch/harness_switch.py). A click on an older card changes nothing.
REDACTION_KINDS = ("bridge_dashboard_rotate", "bridge_redaction_page", "bridge_redaction_list", "bridge_redaction_open",
                   "bridge_redaction_find", "bridge_redaction_add", "bridge_redaction_remove", "bridge_redaction_term",
                   "bridge_redaction_edit", "bridge_redaction_undo", "bridge_redaction_switch", "bridge_redaction_upstream",
                   "bridge_redaction_probe", "bridge_redaction_preview", "bridge_main_redaction", "bridge_main_topic_redaction",
                   "bridge_launch_redaction", "bridge_switch_redaction")
REDACTION_RETIRED = "敏感词脱敏已下线，这次点击没有改任何设置。"
MOVED_CARDS.update({(kind, kind): REDACTION_RETIRED for kind in REDACTION_KINDS})
# The memory's buttons that only said they were offline (T980): 升为全局 under an answer card's 记下了 line and on the older
# 记忆 tab, that tab's 工作区 row, a 专项卡's 删 on its 专项记忆 rows, and the evening digest's 你反复说的 记下 / 不用. Managing
# the memory is the web page's 记忆; a click on an older card changes nothing.
MEMORY_RETIRED = {
    "bridge_memory_promote": "升为全局已下线，这次点击没有改任何东西：到网页设置里的「记忆」把它提到更大的范围。",
    "bridge_memory_to_global": "升为全局已下线，这次点击没有改任何东西：到网页设置里的「记忆」把它提到更大的范围。",
    "bridge_memory_workspace": "这个选项已下线：记忆按全局、专项、话题管，改动到网页设置里的「记忆」。",
    "bridge_project_mem_del": "专项卡上的删除已下线，这次点击没有删任何东西：到网页设置里的「记忆」收起或作废。",
    "bridge_digest_remember": "汇总里的「记下」「不用」已下线，没有记任何东西：待审核的记忆在网页设置里的「记忆」里处理。",
}
MOVED_CARDS.update({(kind, kind): text for kind, text in MEMORY_RETIRED.items()})
# The 设置 card's 工作区 rows, 运行方式 row, 保存用途 and 记住的工作区 (T980): a new topic starts in the home, the repositories are
# the web settings' 工作空间 (its 常用路径). A click on an older card changes nothing.
WORKSPACE_KINDS = ("bridge_main_workspace", "bridge_main_topic_workspace", "bridge_main_topic_run_mode", "bridge_main_notes",
                   "bridge_main_untrust")
WORKSPACE_RETIRED = "这个选项已下线，这次点击没有改任何设置：新话题一律从主目录开始，常用路径在网页设置里的「工作空间」里管。"
MOVED_CARDS.update({(kind, kind): WORKSPACE_RETIRED for kind in WORKSPACE_KINDS})
# The 群聊 card (the 设置 card's 群聊 tab: 启用 / 停用, 设为只读, 免@ and its pages) and the confirmation card the owner's first
# @ in a group sent to his private chat (启用 / 先不启用) were taken out (T987, docs/legacy.md): a group the owner is in opens
# by itself (app/access.py). A click on an older card changes nothing.
GROUP_KINDS = ("bridge_group_switch", "bridge_group_page", "bridge_group_view", "bridge_group_free", "bridge_group_member",
               "bridge_group_members", "bridge_group_confirm")
GROUPS_RETIRED = ("群聊设置已下线，这次点击没有改任何东西：把机器人拉进你在的群，群里的人 @ 它就直接开工；"
                  "不想让哪个群用，把机器人移出那个群。")
MOVED_CARDS.update({(kind, kind): GROUPS_RETIRED for kind in GROUP_KINDS})
# The Feishu 设置 card (the bot menu's 设置, the butler's settings_panel) was taken out: settings are changed on the web page's 设置
# alone. Every button it had, on any of its tabs (配置, 仓库, 记忆, 设备, 诊断, the tab row itself), and 整理专项's 换辅助模型 / 看诊断
# that opened it, gets the one line; nothing changes. 采纳 of its 记忆 tab shares its kind with an answer card's and is told the same
# by app/memory/memory_collect.py AcceptLine.
SETTINGS_KINDS = ("bridge_settings_tab", "bridge_main_enable", "bridge_main_mode", "bridge_main_start", "bridge_main_start_row",
                  "bridge_main_section", "bridge_main_harness", "bridge_main_provider", "bridge_main_model", "bridge_main_effort",
                  "bridge_main_compact", "bridge_main_topic_harness", "bridge_main_topic_provider", "bridge_main_topic_model",
                  "bridge_main_topic_effort", "bridge_main_subagents", "bridge_main_reply_doc", "bridge_main_assist_harness",
                  "bridge_main_assist_provider", "bridge_main_assist_model", "bridge_main_assist_effort", "bridge_main_lead_harness",
                  "bridge_main_lead_provider", "bridge_main_lead_model", "bridge_main_lead_effort", "bridge_nodes_add",
                  "bridge_nodes_remove", "bridge_nodes_refresh", "bridge_memory_open", "bridge_memory_delete",
                  "bridge_tidy_open_settings")
SETTINGS_RETIRED = "飞书里的设置已下线，这次点击没有改任何设置：请到网页工作台的设置页修改。"
MOVED_CARDS.update({(kind, kind): SETTINGS_RETIRED for kind in SETTINGS_KINDS})


def moved_card_text(event) -> str:
    """The notice for a click on a card of a feature that was taken out, else ''."""
    kind, name = action_value(event).get("kind"), str(event.get("action_name") or "")
    for (moved_kind, prefix), text in MOVED_CARDS.items():
        if kind == moved_kind or name.startswith(prefix):
            return text
    return ""


def action_label(kind) -> str:
    action = ACTIONS.get(kind)
    return action.label if action else "卡片操作"


def card_object(event, *names) -> dict | None:
    """The first of the event's ``names`` that is set, as an object: the client sends one or the JSON
    string of one; {} when none is set, None when it is not JSON or not an object."""
    value = next(filter(None, map(event.get, names)), {})
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def action_value(event) -> dict:
    """A click's value; {} when it is missing, not JSON or not an object."""
    return card_object(event, "action_value") or {}


def form_fields(event) -> dict | None:
    """A form's fields, from form_value or formValue; {} when there are none, None when they are not
    JSON or not an object."""
    return card_object(event, "form_value", "formValue")


def click_kind(event) -> str:
    """What the log lines call a click: its value's ``kind``; for a form button, which has none, its
    name without the form's token (开始任务 is ``bridge_launch_submit``); "unknown" without either."""
    kind = action_value(event).get("kind")
    if kind:
        return str(kind)[:40]
    name = str(event.get("action_name") or "")
    if name.startswith(SUBMIT_PREFIX):
        return "bridge_launch_submit"
    return re.sub(r"_[0-9a-f]{24}$", "", name.split(":")[0])[:40] or "unknown"
