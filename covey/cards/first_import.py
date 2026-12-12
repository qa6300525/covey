"""The 首次导入 card (core/first_import.py): what the import already took on its own (本机历史检索、常用路径) and what one click
adds (没做完的事, 专项, 规矩和知识条目, which send excerpts of the sessions to a model and start a project's 负责人), in the
owner's private chat, with 全部导入, 先不导 and 撤销已导入的. Nothing of the second part runs before the owner's click.

``card(view)`` draws one card from ``view`` (the owner picked 一屏列全: every candidate on the card, no folds):

- ``days``, ``kept_days`` (Claude Code's own keeping, core/claude_retention.py), ``sessions`` {claude, codex}, ``turns``;
- ``repos``: the names noted; ``unfinished``: [{repo, branch, when, last, why: [signal]}] (core/import_candidates.py), at most
  SHOWN; ``projects``: [{repo, branch, days, turns, first}]; ``repos_known``: how many repositories get 知识条目;
- ``calls``: about how many model calls the click makes; ``batch``: the batch the buttons carry; ``state``: PENDING (the
  buttons), RUNNING, DONE, SKIPPED, UNDONE or FAILED (a line instead of them, ``outcome`` its words);
- ``done`` once 全部导入 ran: {unfinished: [{repo, branch, summary}] (each with 接着做, ``resumed`` the ones clicked),
  projects: [names handed to the butler], knowledge, rules: how many}.

The words follow the owner's writing guide: what is done and what a click does, plainly, no metaphors, no reassurance.
"""
from __future__ import annotations

from covey.cards import ui
from covey.cards.elements import item, md, note, panel_header, section, styled_panel, text_button
from covey.core.text import literal

ICON = "download_outlined"
TITLE = "首次导入"
ALL = "bridge_first_import_all"  # 全部导入
SKIP = "bridge_first_import_skip"  # 先不导
UNDO = "bridge_first_import_undo"  # 撤销已导入的
RESUME = "bridge_first_import_resume"  # 接着做 (the value carries ``item``, its index in ``done.unfinished``)
KINDS = frozenset({ALL, SKIP, UNDO, RESUME})
LABELS = {ALL: "导入没做完的事、专项和知识条目", SKIP: "先不导入", UNDO: "撤销首次导入",
          RESUME: "接着做导入的事"}  # app/card_actions.py ACTIONS.
SHOWN = 3
PENDING, RUNNING, DONE, SKIPPED, UNDONE, FAILED = "pending", "running", "done", "skipped", "undone", "failed"
WHY = {"asked": "停在你的提问上", "stopped": "被中断", "dirty": "有未提交的改动", "ahead": "分支有未合并的提交"}
TAGS = {PENDING: ("等你选", "blue"), RUNNING: ("在导入", "blue"), DONE: ("已导入", "green"), SKIPPED: ("先不导", "neutral"),
        UNDONE: ("已撤销", "neutral"), FAILED: ("没导完", "orange")}


def _clean(text, limit) -> str:
    text = " ".join(str(text or "").split())
    return literal(text if len(text) <= limit else text[:limit] + "…")


def _when(ts) -> str:
    """``ts`` as the month and day it was (a session's last turn)."""
    text = str(ts or "")
    return f"{int(text[5:7])} 月 {int(text[8:10])} 日" if len(text) >= 10 and text[4] == "-" else _clean(text, 8)


def read_line(view) -> str:
    sessions = view.get("sessions") or {}
    words = f"读了这台机器上 {sum(sessions.values())} 个会话：Claude Code {sessions.get('claude', 0)} 个、" \
            f"Codex {sessions.get('codex', 0)} 个。"
    kept = view.get("kept_days")
    if kept and kept < view.get("days", 90):
        words += f"Claude Code 只保留最近 {kept} 天。"
    return words


def repos_line(view) -> str:
    repos = view.get("repos") or []
    if not repos:
        return "常用路径没有记：会话里用过的目录都不够常用。"
    shown = "、".join(_clean(name, 24) for name in repos[:5]) + ("等" if len(repos) > 5 else "")
    return f"常用路径记了 {len(repos)} 个：{shown}。"


def _where(row) -> str:
    return f"**{_clean(row['repo'], 20)}**" + (f" {_clean(row['branch'], 24)}" if row.get("branch") else "")


def unfinished_lines(view) -> list[str]:
    lines = []
    for row in (view.get("unfinished") or [])[:SHOWN]:
        why = "、".join(WHY.get(key, key) for key in row.get("why") or [])
        lines.append(f"{_where(row)} · {_when(row.get('when'))}：{_clean(row.get('last'), 28)}"
                     + (" " + ui.font(why, "grey") if why else ""))
    return lines


def project_lines(view) -> list[str]:
    return [f"{_where(row)}：{_clean(row.get('first'), 28)} " + ui.font(f"{row.get('days')} 天 {row.get('turns')} 轮", "grey")
            for row in (view.get("projects") or [])[:SHOWN]]


def click_line(view) -> str:
    projects = len(view.get("projects") or [])
    words = f"点「全部导入」后，会把这些会话的摘录发给辅助模型（默认和管家用同一个），判断哪几件真没做完，约 {view.get('calls', 0)} 次调用"
    if projects:
        words += f"；再请管家开 {projects} 个专项，负责人先整理现状发给你，不派活"
    return words + "。"


def buttons(view, kinds=(ALL, SKIP, UNDO)) -> list:
    value = {"batch": view.get("batch", "")}
    made = {ALL: text_button("全部导入", {"kind": ALL, **value}, tone="primary"),
            SKIP: text_button("先不导", {"kind": SKIP, **value}),
            UNDO: text_button("撤销已导入的", {"kind": UNDO, **value})}
    return [made[kind] for kind in kinds]


def done_elements(view) -> list:
    """What 全部导入 took: each unfinished thing with its summary and 接着做 (已交给管家 once clicked), then the rest."""
    done, value = view.get("done") or {}, {"batch": view.get("batch", "")}
    resumed = set(str(key) for key in view.get("resumed") or ())
    elements = [section("导入的结果", "yes_outlined")]
    rows = done.get("unfinished") or []
    if rows:
        elements.append(md(f"**没做完的事 {len(rows)} 件**"))
    for index, row in enumerate(rows):
        line = md(f"{_where(row)}：{_clean(row.get('summary'), 120)}")
        if str(index) in resumed:
            elements.append(item(line, text_button("已交给管家", {"kind": RESUME, "item": index, **value}, disabled=True)))
        else:
            elements.append(item(line, text_button("接着做", {"kind": RESUME, "item": index, **value}, tone="primary")))
    words = []
    if done.get("projects"):
        words.append(f"已请管家开 {len(done['projects'])} 个专项：{'、'.join(_clean(name, 24) for name in done['projects'])}")
    words.append(f"记了 {done.get('knowledge', 0)} 条知识条目")
    words.append(f"{done.get('rules', 0)} 条规矩放进了待审核")
    elements.append(md("；".join(words) + "。"))
    return elements


def card(view) -> dict:
    """The card of ``view`` (the module's docstring), redrawn whole as its state changes."""
    state = view.get("state") or PENDING
    if state == DONE:
        band = ui.conclusion_band("已经导入", "**历史检索、常用路径和没做完的事都导入了**", read_line(view))
        elements = [band, md(f"管家现在能搜你以前做过的事，共 {view.get('turns', 0)} 轮。{repos_line(view)}"),
                    *done_elements(view)]
        if view.get("outcome"):
            elements.append(note(_clean(view["outcome"], 300)))
        elements.append(item(md(" "), text_button("撤销已导入的", {"kind": UNDO, "batch": view.get("batch", "")})))
        head = panel_header(ICON, TITLE, f"最近 {view.get('days', 90)} 天的会话", [TAGS[DONE]])
        return ui.styled(styled_panel(head, elements, f"{TITLE} · {TAGS[DONE][0]}", spacing="8px"))
    band = ui.conclusion_band("已经导入", "**历史检索和常用路径已建好**", read_line(view))
    elements = [band, md(f"管家现在能搜你以前做过的事，共 {view.get('turns', 0)} 轮。{repos_line(view)}")]
    unfinished, projects = unfinished_lines(view), project_lines(view)
    elements.append(section("还可以导入", "add-bold_outlined"))
    if unfinished:
        elements += [md(f"**没做完的事 {len(view.get('unfinished') or [])} 件**"), md("\n".join(unfinished))]
    if projects:
        elements += [md(f"**专项 {len(view.get('projects') or [])} 个**"), md("\n".join(projects))]
    elements.append(md(f"**规矩和知识条目**\n给 {view.get('repos_known', 0)} 个常用仓库各记一份测试、部署方法和踩过的坑；"
                       "你反复交代的要求整理成规矩，放进待审核，你确认后才生效。"))
    if state == PENDING:
        elements.append(note(click_line(view)))
        elements.append(item(md(" "), *buttons(view)))
    elif state == SKIPPED:  # 先不导 is not for ever: 全部导入 and 撤销已导入的 stay on the card.
        elements.append(md(_clean(view.get("outcome") or TAGS[state][0], 300)))
        elements.append(note(click_line(view)))
        elements.append(item(md(" "), *buttons(view, (ALL, UNDO))))
    else:
        elements.append(md(_clean(view.get("outcome") or TAGS[state][0], 300)))
    head = panel_header(ICON, TITLE, f"最近 {view.get('days', 90)} 天的会话", [TAGS.get(state, TAGS[PENDING])])
    return ui.styled(styled_panel(head, elements, f"{TITLE} · {TAGS.get(state, TAGS[PENDING])[0]}", spacing="8px"))
