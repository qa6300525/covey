"""整理专项's cards (docs/projects.md 整理专项, app/project/project_tidy.py): the proposal card (建个专项？), its rename form, the 整理专项 card of
a scheduled or asked-for 整理, and the line a topic's cards get once it joined a project (已归进「X」 · 移出). Each is drawn whole
from its view (a dict kept in the record), so a click redraws it the same way (rule 9: a form that changes replaces the card).
The buttons' kinds are in app/card_actions.py ACTIONS, handled before topic routing (app/unified.py PANELS)."""
from __future__ import annotations

from covey.cards import ui
from covey.cards.elements import (button_row, callback, callback_button, card, collapsible, fits, grey, item, md, note,
                                  panel_header, plain, section, styled_panel, text_button)
from covey.cards.web_links import settings_url
from covey.core.card_limits import TARGET_BYTES, TARGET_NODES
from covey.core.text import cut, literal as literal_text

CREATE_KIND = "bridge_tidy_create"  # 建专项
RENAME_KIND = "bridge_tidy_rename"  # 改个名再建 (a card sent before name_form): the card becomes the rename form
NAMED_KIND = "bridge_tidy_named"  # 建专项 with the name on the card (name_form), or the rename form's
BACK_KIND = "bridge_tidy_back"  # The rename form's 取消: the proposal again (a card sent before name_form)
DECLINE_KIND = "bridge_tidy_decline"  # 暂不考虑 (a proposal card's), 不用 (one row's of the 整理专项 card)
NEVER_KIND = "bridge_tidy_never"  # 以后别提议 (a card sent before name_form)
AUTO_KIND = "bridge_tidy_auto"  # 以后直接建
OK_KIND = "bridge_tidy_ok"  # 好 on one row of the 整理专项 card
ALL_KIND = "bridge_tidy_all"  # 全部照办 (a card of an older release: no new card has it)
LEAVE_KIND = "bridge_tidy_leave"  # 移出 on a topic's card
LESSON_KIND = "bridge_tidy_lesson"  # 记下 under a 不用 or 移出: the owner's reason
START_KIND = "bridge_tidy_start"  # 整理专项 on the 看板 and the 整理专项 card
BOARD_FROM = "board"  # As app/project/tidy_clicks.py BOARD_FROM: a proposal decided under 等你 on the 看板 or 手上的事 (waiting_block).
KINDS = (CREATE_KIND, RENAME_KIND, NAMED_KIND, BACK_KIND, DECLINE_KIND, NEVER_KIND, AUTO_KIND, OK_KIND, ALL_KIND, LEAVE_KIND,
         LESSON_KIND, START_KIND)
LABELS = {CREATE_KIND: "建专项", RENAME_KIND: "改个名再建专项", NAMED_KIND: "改名后建专项", BACK_KIND: "取消改名",
          DECLINE_KIND: "不用这条整理建议", NEVER_KIND: "以后别提议专项", AUTO_KIND: "以后直接建专项", OK_KIND: "照这条整理",
          ALL_KIND: "整理建议全部照办", LEAVE_KIND: "移出专项", LESSON_KIND: "记下整理的理由", START_KIND: "整理专项"}

ICON = "folder-add_outlined"
INTRO = "专项是一件要分几个话题、跨几天推进的事，由一个负责人带着。"
AFTER = "创建后，相关话题将在看板上归为同一专项，由负责人统筹常规问题并汇报进展。"
ASK_AUTO = "你已连续 {} 次直接创建：之后是否自动创建（保留撤回入口）？"
NAME_FIELD, GOAL_FIELD, WHY_FIELD, TOPICS_FIELD, MORE_FIELD = "name", "goal", "why", "topics", "more"
CARD_ROWS = 5
# The 整理专项 card's other lists, each at most this long, the rest counted on a line ("另有 N 条", ``more_line``): a card of a
# 整理 that did or skipped a few hundred things stays within what Feishu takes (core/card_limits.py, WAVE12 W2-D 包 C).
DID_LINES, SKIPPED_LINES, NAMES_SHOWN, LINE_CHARS = 20, 5, 20, 200
OUTCOME = {"done": "已处理", "declined": "不用", "never": "以后不再提议", "failed": "出错", "expired": "已过期"}
PROPOSAL_OUTCOME = {**OUTCOME, "declined": "不管了"}  # The proposal card's word for its 不管了 (暂不考虑 in older releases)
TIDY_ICON = "folder_outlined"
# A suggestion of the 整理专项 card (a row with ``item``, one block each): its tag and its button's verb.
TAGS = {"split": "拆出", "create": "新建", "leave": "移出", "join": "归进", "merge": "合并", "rename": "改名", "fold": "收起"}
VERBS = {"split": "拆出来", "create": "新建", "leave": "移出", "join": "归进", "merge": "合并", "rename": "改名", "fold": "收起"}
SHOWN_TOPICS = 4  # Up to this many topics listed; more: the first SHOWN_TOPICS - 1, the rest folded (“还有 8 个话题”, never “等”).
# A card message is refused over 30 KB (core/card_limits.py): a proposal of 40 topics drawn whole was 32 KB, a 整理专项 card of five
# suggestions of 30 topics each 36 KB. So each is drawn as fully as fits under the targets, one level after another:
# PROPOSAL_FIT is (topics drawn with their summaries, topics listed a line each in the fold under them), FOLD_FIT the topics a
# suggestion's fold lists (with the 整理专项 card's 已经做了 lines); what is left out is counted on a line.
PROPOSAL_FIT = ((8, 30), (4, 12), (2, 0))
FOLD_FIT = ((12, DID_LINES), (4, 10), (0, 5))


def topics_line(labels) -> str:
    """"T12 修登录页 · T15 优化部署脚本": (label, title) pairs."""
    return " · ".join(" ".join(part for part in (label, title) if part) for label, title in labels)


def _value(kind, view, **more):
    return {"kind": kind, "proposal": view.get("proposal", ""), **more}


def topic_link(row) -> str:
    """The T number as a link that opens the topic (app/topic_links.py), or plain when there is no link."""
    label = literal_text(row.get("label") or "话题")
    return f"[{label}]({row['link']})" if row.get("link") else label


def span(row) -> str:
    """"19 天 · 118 轮" of a row (its days and the owner's turns), or ''."""
    days, turns = row.get("days"), row.get("turns")
    parts = ([f"{max(1, round(days))} 天"] if isinstance(days, (int, float)) and days >= 1 else []) + \
            ([f"{turns} 轮"] if isinstance(turns, int) and turns > 0 else [])
    return " · ".join(parts)


def topic_lines(view, shown=PROPOSAL_FIT[0][0], listed=PROPOSAL_FIT[0][1]) -> list:
    """The topics of a proposal as the owner can tell them and judge: the first ``shown`` of them, each its T number as a
    link that opens it, its title and how long it has gone on, then a summary: what it is doing (its 话题要点's 本质) and
    where it is now (its latest conclusion); the rest in a fold (还有 N 个话题), ``listed`` of them a line each, the others
    counted. A view kept before rows (labels only) is drawn as before."""
    rows = view.get("rows")
    if not rows:
        return [md("这几个话题像是一件事：" + literal_text(topics_line(view.get("labels") or ())))]
    lines = [md(f"这 {len(rows)} 个话题像是一件事：" if len(rows) > 1 else "这个话题推了很久，像是一件要长期做的事：")]
    rest = rows[shown:]
    for row in rows[:shown]:
        how_long = span(row)
        lines.append(md(f"**{topic_link(row)}** {literal_text(row.get('title') or '（没有标题）')}"
                        + (f" <font color='grey'>· {how_long}</font>" if how_long else "")))
        summary = ([f"在做：{literal_text(row['essence'])}"] if row.get("essence") else []) + \
                  ([f"现在：{literal_text(row['now'])}"] if row.get("now") else [])
        if summary:
            lines.append(md("\n".join(summary)))
    if rest:
        inside = ([md("\n".join(topic_entry(row) for row in rest[:listed]), size="notation")] if listed else []) + \
            more_line(len(rest) - listed)
        lines.append(collapsible("proposal_more", f"还有 {len(rest)} 个话题", inside, quiet=True, border=False,
                                 padding="0px 0px 0px 0px", icon_position="follow_text"))
    return lines


def choice_text(choice) -> str:
    return " ".join(part for part in (choice.get("label"), choice.get("title")) if part)[:80] or "话题"


def name_form(view):
    """建专项 after the owner's own touches: which topics (``choices``: the proposal's, ticked, then the recent others; a select's
    options are fixed when the card is sent, so any other topic goes in by its T number), the name ready to change, and
    建专项 / 不管了. A view without choices (kept before them) has the name alone."""
    elements = []
    choices = view.get("choices") or []
    if choices:
        chosen = [str(index) for index, choice in enumerate(choices) if choice.get("chosen")]
        elements += [md("**哪些话题**：勾掉不要的，或从最近的话题里加；不在里面的填 T 号"),
                     {"tag": "multi_select_static", "name": TOPICS_FIELD, "width": "fill", "placeholder": plain("选话题"),
                      "options": [{"text": plain(choice_text(choice)), "value": str(index)}
                                  for index, choice in enumerate(choices)], "selected_values": chosen},
                     {"tag": "input", "name": MORE_FIELD, "width": "fill", "max_length": 100,
                      "placeholder": plain("再加话题：填 T 号，比如 T488 T505")}]
    elements += [md("**专项名**：可以直接改"),
                 {"tag": "input", "name": NAME_FIELD, "required": True, "width": "fill", "max_length": 30,
                  "default_value": view.get("name") or "", "placeholder": plain("专项名：对象 + 要达成的事，12 个字以内")}]
    submit = {"tag": "button", "name": "tidy_build", "form_action_type": "submit", "type": "primary",
              "text": plain("建专项"), "behaviors": callback(_value(NAMED_KIND, view))}
    later = {"tag": "button", "name": "tidy_later", "type": "default", "text": plain("不管了"),
             "behaviors": callback(_value(DECLINE_KIND, view))}
    return {"tag": "form", "name": "tidy_name", "elements": [*elements, button_row([submit, later])]}


def proposal_card(view):
    """建个专项？ ``view``: proposal (id), rows [{label, title, link, essence, now, days, turns}] (``topic_lines``; labels [(T 号,
    标题)] in a view kept before them), name, goal, why, first (the first proposal ever: one sentence of what a project is),
    ask_auto (5 in a row: offer 以后直接建), accepted (the count), state (open, or what came of it), changed (what became of
    its topics since it was sent, while open: app/project/tidy_proposals.py follow), note (the line under it once decided), lesson (a
    reason form under a 暂不考虑). Open, it ends with the name to change and 建专项 / 不管了 (``name_form``). As many topics as
    fit under the targets (PROPOSAL_FIT)."""
    for shown, listed in PROPOSAL_FIT:
        drawn = proposal_drawn(view, shown, listed)
        if fits(drawn, TARGET_NODES, TARGET_BYTES):
            break
    return drawn


def proposal_drawn(view, shown, listed):
    """``proposal_card`` with ``shown`` topics drawn whole and ``listed`` more in the fold (``topic_lines``)."""
    elements = topic_lines(view, shown, listed)
    if view.get("why"):
        elements.append(note("为什么提：" + literal_text(view["why"])))
    goal = literal_text(view.get("goal") or "")
    state = view.get("state") or "open"
    if state == "open" and view.get("changed"):
        elements.append(note(literal_text(view["changed"])))
    if goal:
        elements.append(md(f"**目标**：{goal}"))
    if view.get("first"):
        elements.append(note(INTRO))
    elements.append(note(AFTER))
    if state == "open":
        if view.get("ask_auto"):
            elements.append(item(md(ASK_AUTO.format(view.get("accepted") or 5)),
                                 text_button("以后直接建", _value(AUTO_KIND, view), tone="primary")))
        elements.append(name_form(view))
    else:
        elements.append(md(f"<font color='grey'>{literal_text(view.get('note') or PROPOSAL_OUTCOME.get(state, ''))}</font>"))
        if state == "done" and view.get("project_id"):
            from covey.cards.steer_form import TALK_KIND, TALK_LABEL
            actions = [ui.row_button(TALK_LABEL, tone="primary",
                                     value={"kind": TALK_KIND, "project_id": str(view["project_id"])})]
            if view.get("project_url"):
                actions.append(ui.link_button("打开专项卡", str(view["project_url"])))
            elements.append(button_row(actions))
        if view.get("lesson"):
            elements.append(lesson_form(_value(LESSON_KIND, view)))
    title = "建个专项？" if state == "open" else f"专项提议 · {PROPOSAL_OUTCOME.get(state, '已处理')}"
    return styled_panel(panel_header(ICON, title, subtitle="整理专项"), elements, f"{title} · {view.get('name') or ''}")


def rename_form(view):
    """改个名再建: the name and the goal, both filled in with the proposal's, and 建专项 / 取消."""
    name = {"tag": "input", "name": NAME_FIELD, "required": True, "width": "fill", "max_length": 30,
            "default_value": view.get("name") or "", "placeholder": plain("专项名：对象 + 要达成的事，12 个字以内")}
    goal = {"tag": "input", "name": GOAL_FIELD, "width": "fill", "max_length": 200, "default_value": view.get("goal") or "",
            "placeholder": plain("目标：做到什么算完")}
    submit = {"tag": "button", "name": "tidy_named", "form_action_type": "submit", "type": "primary",
              "text": plain("建专项"), "behaviors": callback(_value(NAMED_KIND, view))}
    back = {"tag": "button", "name": "tidy_back", "type": "default", "text": plain("取消"),
            "behaviors": callback(_value(BACK_KIND, view))}
    elements = [md("建成一个专项：" + literal_text(topics_line(view.get("labels") or ()))),
                {"tag": "form", "name": "tidy_rename", "elements": [name, goal, button_row([submit, back])]},
                note("你取的名字以后不会被整理专项改掉。")]
    return styled_panel(panel_header(ICON, "改个名再建", subtitle="整理专项"), elements, "改个名再建专项")


def lesson_form(value):
    """One line for why (optional): the judge reads it as a rule of 整理专项 from then on."""
    field = {"tag": "input", "name": WHY_FIELD, "width": "fill", "max_length": 200,
             "placeholder": plain("为什么不对（可以不写）：这句话会记进整理的规则")}
    # Not the form's own name: Feishu refuses a card whose two components share one (code 230099, ErrCode 11310).
    submit = {"tag": "button", "name": "tidy_lesson_save", "form_action_type": "submit", "type": "default", "size": "small",
              "text": plain("记下"), "behaviors": callback(value)}
    return {"tag": "form", "name": "tidy_lesson", "elements": [field, submit]}


def lesson_card(text, value=None):
    """The answer to 移出 under a topic's card: what happened, and the reason form (``value`` its button's) when there is one."""
    elements = [md(literal_text(text))]
    if value is not None:
        elements.append(lesson_form(value))
    return card(elements, "整理专项", default_width=True, update_multi=True, padding="10px 12px 10px 12px", spacing="6px")


def suggestion_words(found) -> dict:
    """What a suggestion says, plain (the card escapes it, the web page shows it as it is): {tag, verb, headline, from}. ``found``: a
    row's ``item`` (app/project/tidy_words.py row_item): kind, name, project (its project's name), projects (a merge's names), topics."""
    kind, name, project = found.get("kind") or "", found.get("name") or "", found.get("project") or ""
    topics = found.get("topics") or ()
    one = topics[0] if len(topics) == 1 else None
    who = " ".join(part for part in ((one or {}).get("label"), (one or {}).get("title")) if part) if one else f"{len(topics)} 个话题"
    merged = "和".join(f"「{each}」" for each in found.get("projects") or ())
    headline = {"split": f"拆出新专项「{name}」", "create": f"新建专项「{name}」", "leave": f"把 {who} 移出「{project}」",
                "join": f"把 {who} 归进「{project}」", "merge": f"合并{merged}" + (f"，叫「{name}」" if name else ""),
                "rename": f"「{project}」改名「{name}」", "fold": f"收起「{project}」"}.get(kind, kind)
    origin = f"从「{project}」移过去 {len(topics)} 个话题" if kind == "split" and project else ""
    return {"tag": TAGS.get(kind, kind), "verb": VERBS.get(kind, "好"), "headline": headline, "from": origin}


def topic_entry(topic) -> str:
    """``T12 设置卡批量编辑``, the T number a link that opens the topic when it has one."""
    label = literal_text(topic.get("label") or "话题")
    shown = f"[{label}]({topic['link']})" if topic.get("link") else label
    return f"{shown} {literal_text(topic['title'])}" if topic.get("title") else shown


def topic_list(topics, fold_id, listed=FOLD_FIT[0][0]) -> list:
    """The topics, one a line: all of them up to SHOWN_TOPICS, else the first few and the rest in a fold (还有 N 个话题), at
    most ``listed`` of those a line each and the others counted."""
    if not topics:
        return []
    if len(topics) <= SHOWN_TOPICS:
        return [md("\n".join(topic_entry(each) for each in topics), size="notation")]
    head, rest = topics[:SHOWN_TOPICS - 1], topics[SHOWN_TOPICS - 1:]
    inside = ([md("\n".join(topic_entry(each) for each in rest[:listed]), size="notation")] if listed else []) + \
        more_line(len(rest) - listed)
    return [md("\n".join(topic_entry(each) for each in head), size="notation"),
            collapsible(fold_id, f"还有 {len(rest)} 个话题", inside,
                        quiet=True, border=False, padding="0px 0px 0px 0px", icon_position="follow_text")]


def suggestion_block(row, run, index, listed=FOLD_FIT[0][0]):
    """One suggestion of the 整理专项 card in a thin frame: its tag and what it does in bold, where its topics come from, 原因, 目标,
    its topics (``listed``: how many its fold lists), then its verb and 不用 at the left under them; once decided, what came of it
    in grey instead of the buttons."""
    found = row["item"]
    words = suggestion_words(found)
    elements = [md(f"<text_tag color='violet'>{words['tag']}</text_tag> **{literal_text(words['headline'])}**")]
    if words["from"]:
        elements.append(md(grey(literal_text(words["from"])), size="notation"))
    if found.get("why"):
        elements.append(md("原因：" + literal_text(found["why"])))
    if found.get("goal"):
        elements.append(md(grey("目标：" + literal_text(found["goal"])), size="notation"))
    elements += topic_list(list(found.get("topics") or ()), f"tidy_more_{index}", listed)
    state = row.get("state") or "open"
    if state == "open" and row.get("note"):  # What changed since it was proposed.
        elements.append(md(grey(literal_text(row["note"])), size="notation"))
    if state == "open":
        value = {"run": run, "proposal": row.get("proposal", "")}
        elements.append({"tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px", "columns": [
            {"tag": "column", "width": "auto", "elements": [callback_button(words["verb"], {"kind": OK_KIND, **value},
                                                                              style="primary", size="small")]},
            {"tag": "column", "width": "auto", "elements": [callback_button("不用", {"kind": DECLINE_KIND, **value},
                                                                              style="text", size="small")]}]})
    else:
        said = literal_text(row.get("note") or OUTCOME.get(state, ""))
        elements.append(md(f"<font color='red'>{said}</font>" if state == "failed" else grey(said), size="notation"))
    return ui.container(elements, border="grey", radius="8px", padding="10px 12px 10px 12px", spacing="6px")


TIDY_SPAN_COUNT = "最近 7 天动过的 {} 个话题"


def undecided(rows) -> int:
    """How many of the 整理专项 card's ``rows`` still wait for the owner: a row he decided (照办了、不用、没做成、已过时) does not."""
    return sum(1 for row in rows if (row.get("state") or "open") == "open")


def tidy_band(view, rows):
    """The 整理专项 card's conclusion band (docs/ui.md 5.1) over its suggestions: how many wait for the owner, and what was read."""
    waiting = undecided(rows)
    total = (view.get("progress") or {}).get("total") or 0
    read = "看了" + (TIDY_SPAN_COUNT.format(total) if total else TIDY_SPAN) + ("，每条单独定" if waiting > 1 else "")
    headline = ui.number(waiting, "条建议") if waiting else "**本轮建议已全部处理**"
    return ui.conclusion_band("要你定 · 整理专项" if waiting else "整理专项", headline, read)


# What a 整理 that failed says next, by its reason's kind (core/assist.py kind_of; app/project/tidy_run.py failed): (words, whether
# it offers 去网页换辅助模型, a link to the web page's 设置 模型 page where 辅助模型 is; none without the web page).
SETTINGS_LINK = "去网页换辅助模型"
NEXT = {
    "passing": ("可以过一会儿再试。", False),
    "refused": ("整理专项会向模型发送近 7 天话题里的对话内容；可换一个辅助模型再试，同一模型 6 小时内不会重复触发。", True),
    "break": ("该辅助模型暂不可用，可换一个辅助模型，或检查它的登录与额度。", True),
    "not_asked": ("请在网页设置的「模型」页选一个可用的辅助模型后再试。", True),
    "one_off": ("请重试；若仍出错，建议换一个辅助模型。", True),
}


def failed_block(view) -> list:
    """A failed 整理's part of its card: what went wrong through which Harness (``why``, app/project/tidy_run.py failed_words), what
    to do next (NEXT by ``why_code``'s kind) and, with the web page, the link to its 模型 page (SETTINGS_LINK). A view kept before
    ``why_code`` says its reason alone (no 过一会儿再试 it may not deserve)."""
    from covey.core.assist import kind_of
    why = literal_text(view.get("why") or "出错了")
    code = str(view.get("why_code") or "")
    if not code:
        return [md(f"这次没整理成：{why}。")]
    kind = "passing" if view.get("retry") else kind_of(code) or "one_off"
    words, link = NEXT.get(kind, NEXT["one_off"])
    out = [md(f"这次没整理成：{why}。"), note(words)]
    url = settings_url("config") if link else ""
    if url:
        out.append(ui.link_button(SETTINGS_LINK, url))
    return out


def shortened(line) -> str:
    """One line of a list as it is, cut to LINE_CHARS only when longer."""
    line = str(line or "")
    return line if len(line) <= LINE_CHARS else cut(line, LINE_CHARS)


def more_line(left) -> list:
    """The grey line under a list cut short: 另有 N 条 (none when nothing was left out)."""
    return [note(f"另有 {left} 条没列出")] if left > 0 else []


def names_line(names) -> str:
    """Project names on one line, at most NAMES_SHOWN of them, the rest counted ("等 N 个")."""
    shown = "、".join(f"「{literal_text(shortened(name))}」" for name in names[:NAMES_SHOWN])
    return shown + (f" 等 {len(names)} 个" if len(names) > NAMES_SHOWN else "")


def tidy_card(view):
    """The 整理专项 card. ``view``: run (id), state (running, done, failed), progress {done, total, current} while it runs, why (the
    failure in words), did [lines done at once], rows [{proposal, line, state, note}] (at most CARD_ROWS), left (how many more
    suggestions there were than CARD_ROWS), skipped {words}, scope (the words it was narrowed to). Its folds and lists as long
    as fit under the targets (FOLD_FIT)."""
    for listed, did_lines in FOLD_FIT:
        drawn = tidy_drawn(view, listed, did_lines)
        if fits(drawn, TARGET_NODES, TARGET_BYTES):
            break
    return drawn


def tidy_drawn(view, listed, did_lines):
    """``tidy_card`` with ``listed`` topics in a suggestion's fold and ``did_lines`` lines of 已经做了."""
    state = view.get("state") or "running"
    rows = list(view.get("rows") or ())[:CARD_ROWS]
    elements = []
    if view.get("scope"):
        elements.append(note(f"只整理和「{literal_text(view['scope'])}」有关的"))
    if state == "running":
        progress = view.get("progress") or {}
        current = progress.get("current") or ""
        line = f"正在读 {literal_text(current)}（{progress.get('done', 0)}/{progress.get('total', 0)}）" if current else \
            "正在整理……" if not progress.get("total") else f"正在判断（{progress.get('total')} 个话题）"
        elements.append(md(line))
    elif state == "failed":
        elements += failed_block(view)
    did = list(view.get("did") or ())
    if did:
        elements += [section("已经做了")] + [md("· " + literal_text(shortened(line))) for line in did[:did_lines]]
        elements += more_line(len(did) - did_lines)
    proposed = [name for name in view.get("proposed") or () if name]
    if proposed:
        # Each new project is a proposal card of its own, with its topics linked and summed up, to change and confirm one by one.
        elements += [section(f"新专项的提议（{len(proposed)} 个）"), md(names_line(proposed)),
                     note("每个一张提议卡，在下面：话题都列全、能点开、带摘要，可以增删话题、改名，再逐个确认。")]
    if rows and all(row.get("item") for row in rows):
        # Each suggestion a block of its own (one long line of a dozen T numbers, the action and its reason mixed and
        # the buttons beside the middle of it, reads as a mess). Rows kept before ``item`` are drawn as before, below.
        elements.insert(0, tidy_band(view, rows))
        elements += [suggestion_block(row, view.get("run", ""), index, listed) for index, row in enumerate(rows)]
    elif rows:
        waiting = undecided(rows)
        elements.append(section(f"要你定的（{waiting} 条）" if waiting else f"本轮建议已全部处理（{len(rows)} 条）"))
        for row in rows:
            line = row.get("line") or "" if row.get("md") else literal_text(row.get("line") or "")
            if (row.get("state") or "open") == "open":
                elements.append(item(md("· " + line), text_button("知道了", {"kind": OK_KIND, "run": view.get("run", ""),
                                                                        "proposal": row.get("proposal", "")}, tone="primary"),
                                     text_button("不用", {"kind": DECLINE_KIND, "run": view.get("run", ""),
                                                        "proposal": row.get("proposal", "")})))
            else:
                elements.append(md(f"· {line} <font color='grey'>{literal_text(row.get('note') or OUTCOME.get(row.get('state'), ''))}</font>"))
        # No 全部照办: each one is the owner's own yes. A card sent before keeps its button.
    if rows and view.get("left"):
        elements.append(note(f"另有 {view['left']} 条建议没列出，下次整理再提"))
    pending = [name for name in view.get("pending") or () if name]
    if pending:
        # What this 整理 would propose again and still waits for him: named, to decide on the 看板 — never “没有要改的” while they wait.
        elements += [section(f"还在等你定（{len(pending)} 个）"), md(names_line(pending)),
                     note("之前提过、你还没定。在看板的专项区可以直接点「建专项」或「不管了」。")]
    if state == "done" and not did and not rows and not proposed and not pending:
        elements.append(md("专项和最近动过的话题都看过了，没有要改的。"))
    skipped = list(view.get("skipped") or ())
    for words in skipped[:SKIPPED_LINES]:
        elements.append(note(words if view.get("skipped_md") else literal_text(shortened(words))))  # Markdown is never cut.
    elements += more_line(len(skipped) - SKIPPED_LINES)
    # What still waits for him, as the band counts it: a row he decided is not a suggestion any more (T647 B7: the tag said
    # "3 条建议" in the waiting colour over a card whose one open row was left, and never 整理好了 once all were decided).
    count = undecided(rows) + len(proposed) + len(pending)
    tags = ((("正在整理", "blue"),) if state == "running" else (("没整理成", "red"),) if state == "failed"
            else ((f"{count} 条建议", "orange"),) if count else (("整理好了", "green"),))
    head = panel_header(TIDY_ICON, "整理专项", subtitle=f"专项和{TIDY_SPAN}", tags=tags)
    return ui.banded(styled_panel(head, elements, "整理专项", spacing="8px" if ui.has_band(elements) else "6px"))


def joined_element(name, topic, pid):
    """The line a topic's card gets once it joined a project: 已归进「X」 and 移出."""
    return item(note(f"已归进专项「{literal_text(name)}」"),
                text_button("移出", {"kind": LEAVE_KIND, "topic_id": topic, "project_id": pid}))


def joined_card(name, topic, pid):
    """The line alone, in the thread of a topic that has neither a topic card nor a status card to carry it."""
    return card([joined_element(name, topic, pid)], f"已归进专项「{name}」", default_width=True, update_multi=True,
                padding="8px 12px 8px 12px")


TIDY_SPAN = "最近 7 天动过的话题"  # Topics with a turn in the last 7 days, not the ones opened then.
START_LINE = f"把专项和{TIDY_SPAN}重新看一遍，给出建议"


WAITING_LINE = "要你定：建个专项"  # A waiting proposal's line, its topics after it (``waiting_block``).
WAITING_WHERE = "在它的提议卡或菜单「看板」上定"  # Where one without buttons is decided.
GOAL_CHARS = 60  # Of a proposal's goal on its grey line (as cards/board.py GOAL_CHARS).


def waiting_block(item, origin=BOARD_FROM, *, act=True):
    """A proposal waiting for the owner (core/board_read.py Asks.proposals), drawn under 等你 as a topic row is (docs/ui.md
    2.2: 等你定 is 等你) on the 看板, 手上的事 and 早晚汇总: 等你 in its colour, 提议 and its name, its topics (each a link of its
    own: the block is not one), its goal, and 建专项 / 不管了 that act on it from there (app/project/tidy_clicks.py BOARD_FROM: the
    proposal's own card is redrawn, then the one clicked). ``item``: {id, name, goal, rows: its topics {label, title, url}};
    ``origin``: the clicks' ``from``; ``act`` False: no buttons, where it is decided said instead (a card that is a record
    of its time)."""
    topics = " · ".join(ui.topic_ref(row.get("label"), row.get("title"), row.get("url") or "") for row in item.get("rows") or ())
    left = [md(f"{ui.state_word('waiting')} <text_tag color='violet'>提议</text_tag> "
               f"**「{literal_text(item.get('name') or '')}」**", size="normal_v2"),
            md(WAITING_LINE + (f"，收进 {topics}" if topics else ""), size="normal_v2")]
    if item.get("goal"):
        left.append(md(grey("目标：" + literal_text(cut(item["goal"], GOAL_CHARS))), size="notation"))
    if not act:
        left.append(md(grey(WAITING_WHERE), size="notation"))
    value = {"proposal": item.get("id") or "", "from": origin}
    buttons = [ui.row_button("建专项", tone="primary", value={"kind": CREATE_KIND, **value}),
               ui.row_button("不管了", tone="text", value={"kind": DECLINE_KIND, **value})] if act else []
    return ui.container([ui.beside(left, buttons)], padding="6px 4px 6px 4px", radius="8px")


def board_rows(names):
    """The 专项 part of the bot menu's 看板 and of 早晚汇总 (cards/digest.py, COVEY_PROJECT_TIDY on): the projects by name, and 整理专项 at once."""
    shown = "、".join(f"「{literal_text(name)}」" for name in names[:6]) + (f" 等 {len(names)} 个" if len(names) > 6 else "")
    return [section(f"专项（{len(names)}）"), md(shown if names else "<font color='grey'>还没有专项</font>"),
            item(md(START_LINE), text_button("整理专项", {"kind": START_KIND}, tone="primary"))]
