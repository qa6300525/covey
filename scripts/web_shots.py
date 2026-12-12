"""The web workbench screenshots in README.md and README.en.md (docs/media/screenshots/10-13): the self-hosted page
(web/, built by web/deploy/selfhost/build.sh) started on 127.0.0.1 with a throwaway database, filled with demo data
through Covey's own sync (WebSync.push_once over a state directory that holds only made-up records), logged in the way
the page logs in (a login request, the owner's approval pushed as Covey pushes it), and shot by a headless Chromium
(docs/testing.md 网页截图).

    bash web/deploy/selfhost/build.sh /absolute/covey-web                       # once: the self-hosted build
    <python with Playwright> -B scripts/web_shots.py --build /absolute/covey-web --out /absolute/shots [--browser /absolute/headless_shell]
    <python with Pillow> -B scripts/web_shots.py --out /absolute/shots --install   # the four README ones into docs/media/screenshots

Every page (看板, 专项, 大厅, a topic) at a desktop and a phone size, dark and light: web-<page>-<size>-<theme>.png.
More, asked by name (``--pages pins,pinlist,assist,proxy,tidy,memory,quota,rail,schedules,schedule_form,session,leadsession,devices,usage,usage30``; their demo data is pushed only then, so the README's four
stay as they are): 设置's 模型 with 辅助模型 and its latest outcomes (``assist``) and 代答 logged out (``proxy``), the 看板's 整理专项 after a 整理 that
failed (``tidy``), the one-page 记忆 (``memory``: 待审核 on top, 全局, three projects, a topic's rule; ``demo_memory``), 设置's
账号与额度 (``quota``: a gateway pool with one account spent on its week, opened; a source that stopped reading; ``demo_quota``)
and the 看板 with every part of its right rail (``rail``: the same 额度 and a Covey 定时回看; ``demo_rail``), and the 会话体检 opened on the 大厅's head (``session``) and on a project's 对话 (``leadsession``),
and 设置's 工作空间 with each machine's 监控图 (``devices``: five made-up machines, one tight, one offline, one idle, one whose CPU only
began to be measured; ``demo_devices``), and 设置's 用量 on today (``usage``), on the last 30 days (``usage30``), with its calendar open (``usage_cal``) and at its table of
days (``usage_table``): six weeks of made-up turns over the demo's topics and models, ``demo_usage``.
置顶 (v59) on the sidebar (``pins``) and atop the phone's 话题 page (``pinlist``): T6, T9 and T4 pinned, ``demo_pins``.
群里的话题 (v61, U36): the sidebar's 群聊 with the board (``groups``), the phone's 话题 page (``grouplist``), a group's topics (``groupone``) and
a group's topic page (``grouptopic``): three topics of a made-up group, one a colleague's, ``demo_groups``.
``--stability`` shoots nothing and checks instead that the page holds still (docs/testing.md 网页稳定性检查; docs/ui.md 第 8 节
手感, U24, U25): on a desktop and a phone, each page's first screen shifts (layout shift, CLS) at most MAX_SHIFT, the document
itself neither scrolls nor overflows sideways, nor does the page's own scroller (看板, 话题, 对话, 设置 …: PAGE_SCROLLERS; T1093) overflow
sideways (the demo has 代发 drafts longer than a phone is wide, ``demo_drafts``), a computer's page titles sit at one height, a phone's composer is at least
16px (iOS zooms the page into anything smaller), a phone's topic page has no tab bar, and the page cannot be zoomed;
stability.json in --out says what was measured, and the exit code is 1 when a check fails.
``--against <an older build>`` checks that a change of styles changed nothing on the page (docs/testing.md 改样式不改样子):
each of --pages at each of AGAINST_SIZES (1440, 1024, 390 and 402 wide) and theme, as the older build's files draw it and as
--build's do, on the same server and data with the page's clock held, animations held still; every pixel of the two
screenshots and every element's computed style are compared, leaving out custom properties only the newer page has (a new
token nothing reads draws nothing; one that is read shows in the properties reading it) (a pair that differs is shot
again, up to twice, the order turned round: only what differs every time counts),
compare.json and diff-*.png in --out say what differs, and the exit code is 1 when anything does.
``--variants`` shoots the samples of docs/ui.md 第 12 节 too (VARIANTS: A is the page as built, B and C are drawn
over it in the browser only, never in the page's code): web-<page>-<variant>-<size>-<theme>.png.
Only demo data: a demo-app story (a topic waiting on a question, one running, one stopped, one with an unseen result, a
project with its lead and memory, the butler), no real name, chat, open_id or path. The server listens on 127.0.0.1
only and is stopped, its whole process group, before the script ends.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
SHOTS_DIR = REPO / "docs" / "media" / "screenshots"
CHAT = "oc_demo_owner"
PID = "d3m0a1b2c3d4"
# The butler on, as in a deployment that never set COVEY_BUTLER=0 (the tests' support package turns it off): its 会话体检 shows.
SWITCHES = {"COVEY_PROJECTS": "1", "COVEY_REVISIT": "1", "COVEY_SCHEDULES": "1", "COVEY_MEMORY": "1",
            "COVEY_KNOWLEDGE": "1", "COVEY_PROJECT_MEMORY": "1", "COVEY_BUTLER": "1"}
TITLES = {"claude": "Claude Code", "codex": "Codex"}  # The Harnesses the demo routes, as the Bridge's apps name them.
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
# 群里的话题 (v61, demo_groups): a made-up group and its key as Covey derives it (app/web/web_sync.py group_scope).
GROUP = "oc_demo_group"
GROUP_KEY = "c_" + __import__("hashlib").sha256(GROUP.encode()).hexdigest()[:10]
PAGES = {"board": "/", "project": f"/projects/{PID}", "hall": "/butler", "topic": "/topics/" + "7" * 32}
README_PAGES = ("board", "project", "hall", "topic")  # The default: the README's.
EXTRA = {"pins": "/", "pinlist": "/topics", "assist": "/settings/config", "proxy": "/settings/proxy", "tidy": "/", "memory": "/memory", "quota": "/settings/quota", "rail": "/",
         "devices": "/settings/workspace?at=devices", "rules": "/settings/workspace?at=rules", "turns": "/settings/workspace?at=turns", "usage": "/settings/usage?r=today", "usage30": "/settings/usage?r=30",
         "usage_cal": "/settings/usage?r=7", "usage_table": "/settings/usage?r=7",
         "schedules": "/schedules", "schedule_form": "/schedules",
         "session": "/butler", "leadsession": f"/projects/{PID}/chat", "topicsession": "/topics/" + "7" * 32,
         # The rest of the page's routes, for --against (a change of styles reaches every page): 专项一览, 搜索, 新话题, 话题.
         "projects": "/projects", "search": "/search", "new": "/new", "topics": "/topics",
         "settings": "/settings",  # Shot only when named. 设置 itself: a list on a phone (U27), its first tab on a computer.
         # 群里的话题 (v61, U36): the sidebar's 群聊 and the board, the phone's 话题 page, a group's topics, a group's topic page (demo_groups).
         "groups": "/", "grouplist": "/topics", "groupone": "/topics?group=" + GROUP_KEY, "grouptopic": "/topics/" + "b" * 32,
         # 专项简报（时间轴、预计与实际、token 表），和停住的话题（结论带里的恢复按钮）：手机上都出过框、被裁过
         "brief": f"/projects/{PID}/brief", "stopped": "/topics/" + "5" * 32}
FOCUS = {"tidy": ".td-panel", "rail": ".br-del", "usage_table": ".us-table", "rules": "#ws-rules", "turns": "#ws-turns"}  # What of the page is shot (scrolled to).
# Done on the page before it is shot: 账号与额度 opens the gateway's pool (folded by default) to show its rows under the averages.
PREPARE = {"quota": "() => { for (const row of document.querySelectorAll('.mq-fold')) { if (row.textContent.includes('Claude 网关')) row.click(); } }",
           # 记忆: 展开待确认建议，让截图直接看到推断全局、放行授权与重复收起审查。
           "memory": "() => { for (const b of document.querySelectorAll('button')) { if (b.textContent.includes('展开逐条处理')) { b.click(); break; } } }",
           # 工作空间与设备: 展开训练机的监控趋势图，直接呈现 CPU/内存/磁盘曲线与常用路径。
           "devices": "() => { const btns = [...document.querySelectorAll('button')].filter(b => b.textContent.includes('展开趋势图')); if (btns[1]) btns[1].click(); else if (btns[0]) btns[0].click(); }",
           # 周期任务's form: 新建 opened, a rule picked, so its preview and the hint under 要做的事 show.
           "schedule_form": "() => { document.querySelector('[data-testid=schedule-new]')?.click(); }",
           # 用量's calendar opened (T1010), its range the 7 days.
           "usage_cal": "() => document.querySelector('.us-pick')?.click()",
           # The list with a schedule's 最近 N 次 opened: a time skipped and why, a catch-up that failed.
           "schedules": "() => { for (const b of document.querySelectorAll('button')) { if (b.textContent.includes('最近')) b.click(); } }",
           # 会话状态 (docs/ui.md U21): the chip on 大厅, 专项对话 and 话题页, opened.
           "session": "() => document.querySelector('[data-testid=session-chip]')?.click()",
           "leadsession": "() => document.querySelector('[data-testid=session-chip]')?.click()",
           "topicsession": "() => document.querySelector('[data-testid=session-chip]')?.click()",
           # 角色规则 (docs/ui.md U31): 负责人 picked and a line added to its addition, so the count before a save shows.
           "rules": """() => { for (const b of document.querySelectorAll('[role=radio]')) { if (b.textContent === '负责人') b.click(); }
               const ta = document.querySelector('[data-testid=role-text-lead]'); if (!ta) return;
               Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(ta, ta.value + '\\n- 汇报重点：线上资产变更、实测核心发现、待拍板项。');
               ta.dispatchEvent(new Event('input', { bubbles: true })); }""",
           # 这一轮会带什么 opened into its layers.
           "turns": "() => document.querySelector('[data-testid=workspace-turns] .ws-turns-h')?.click()"}
# The samples (docs/ui.md 第 12 节) drawn over the built page in the browser: (sizes, CSS, script). A is the page itself.
SAMPLE_CSS = {
    "tidy-B": ".cv .td-sample-banner{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:0 0 14px;padding:10px 14px;"
              "border-radius:10px;background:color-mix(in srgb,var(--st-stopped) 14%,var(--s1));color:var(--st-stopped);"
              "font-size:13.5px;line-height:1.5}.cv .td-sample-banner span{flex:1 1 240px}",
}
SAMPLE_JS = {
    "tidy-B": """() => { const why = document.querySelector('.td-fail-w'); const panel = document.querySelector('.td-panel');
        const scroll = document.querySelector('.nb-scroll'); if (!why || !panel || !scroll) return;
        const bar = document.createElement('div'); bar.className = 'td-sample-banner';
        const words = document.createElement('span'); words.textContent = '整理专项 · ' + why.textContent;
        const go = document.createElement('a'); go.className = 'btn sm'; go.textContent = '去设置'; go.href = '/settings/config';
        const ok = document.createElement('button'); ok.className = 'btn sm txt'; ok.textContent = '知道了';
        bar.append(words, go, ok); panel.style.display = 'none'; scroll.prepend(bar); scroll.scrollTop = 0; }""",
}
VARIANTS = {"tidy": {"B": ("desktop", "phone")}}
SIZES = {"desktop": dict(viewport={"width": 1440, "height": 900}, device_scale_factor=2),
         "phone": dict(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True)}
SCALE_SIZES = {"desktop": SIZES["desktop"],
               "narrow": dict(viewport={"width": 1024, "height": 768}, device_scale_factor=1),
               "phone": SIZES["phone"]}
# 大样本稳定性夹具（--stability --scale）：500 话题、50 专项、1 个 1000 轮管家、1 个 200 步在跑话题
SCALE_COUNTS = {"topics": 500, "projects": 50, "butler_turns": 1000, "running_steps": 200}
SCALE_RUNNING_ID = "a" * 32
# 手机矩阵的压力夹具（demo_stress）：40 字的专项、轮次铺满 18 天、带 30 列表格和 Markdown 链接的回答、在跑 200 步长命令的话题
STRESS_PID = "a7c3e5d9b1f2"
STRESS_PROJECT = "手机端工作台大重构第零批：门禁先行、红灯基线、七档视口矩阵和改造前的全站截图基线"
STRESS_DAYS = 18
STRESS_STEPS = 200
STRESS_ANSWER = "c" * 32
STRESS_LONG = "d" * 32
STRESS_CONFIG = {"model": "claude:claude-opus-5-5", "effort": "xhigh", "work_mode": "auto", "workspace": "demo-app"}
# 看板「在做」的长短标题：(标题, 这一步, 跑了多久秒, (第几步, 共几步))；这一步为空的没有进度，第二行只写「在做」和跑了多久
STRESS_RUNNING = (
    ("手机看板在做一栏的长标题折成两行，这一步也写得很长，而且已经跑了一个多小时", "提交改动并通过批量合入上线核验", 4020, (4, 5)),
    ("对话区源码架构根因与重设计方案", "第 0 步数据修正：开工核对", 3060, (0, 6)),
    ("品鉴seed-serving模型对比", "调研现有评测题集、真实仓库题源与 Kimi 基线的差距", 360, (0, 3)),
    ("修错字", "", 60, (0, 0)),
)
# The README's screenshots: shot -> (its name in docs/media/screenshots, width in pixels).
README = {
    "web-board-desktop-dark.png": ("10-web-board.png", 1600),
    "web-board-desktop-light.png": ("10-web-board-light.png", 1600),
    "web-project-desktop-light.png": ("11-web-project.png", 1600),
    "web-project-desktop-dark.png": ("11-web-project-dark.png", 1600),
    "web-hall-desktop-dark.png": ("12-web-hall.png", 1600),
    "web-hall-desktop-light.png": ("12-web-hall-light.png", 1600),
    "web-board-phone-dark.png": ("13-web-phone.png", 585),
    "web-board-phone-light.png": ("13-web-phone-light.png", 585),
    "web-topic-phone-dark.png": ("14-web-phone-topic-dark.png", 585),
    "web-topic-phone-light.png": ("14-web-phone-topic-light.png", 585),
    "web-memory-A-desktop-light.png": ("15-web-memory-light.png", 1600),
    "web-memory-A-desktop-dark.png": ("15-web-memory-dark.png", 1600),
    "web-devices-A-desktop-light.png": ("16-web-workspace-light.png", 1600),
    "web-devices-A-desktop-dark.png": ("16-web-workspace-dark.png", 1600),
    "web-schedules-A-desktop-light.png": ("17-web-schedules-light.png", 1600),
    "web-schedules-A-desktop-dark.png": ("17-web-schedules-dark.png", 1600),
}


def demo_state(state, now):
    """Write the demo's records into the empty state directory ``state``: Covey's own writers, made-up words only."""
    sys.path[:0] = [str(REPO), str(REPO / "tests")]
    from support.records import write_job, write_topic
    from covey.core import butler, project_memory, projects
    from covey.core.butler import butler_topic_id
    from covey.core.history_storage import append_history
    from covey.core.state import write_json
    from covey.core.topic_seen import record_reads
    os.environ.update(SWITCHES)  # After the imports: the tests' support package clears COVEY_* for its own isolation.

    butler.configure_state(state)

    def history(topic, rows):
        for i, (role, text) in enumerate(rows):
            append_history(state / "topics" / topic / "history.jsonl", role, text, {"message_id": f"om_{topic[:6]}_{i}"})

    def iso(seconds):  # As job records keep a time (core/state.py epoch_seconds reads it).
        return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(seconds))

    owner = butler_topic_id(CHAT)
    write_topic(state, topic_id=owner, chat_id=CHAT, harness_id="claude", main_thread=True, workspace_name="demo-app",
                workdir="/absolute/demo-app")
    write_job(state, "k-butler", topic_id=owner, chat_id=CHAT, job_id=31, status="done", model="claude-opus-5-5",
              harness_id="claude", message_id="om_butler_1", started_at=now - 1500, finished_at=now - 1480,
              input_tokens=118_000, output_tokens=3_200, cache_read_tokens=106_000,
              # 会话状态 (app/web/web_session.py): its session, breakdown and where its next turn starts from.
              session_id="demo-butler-session", context_tokens=67_000,
              memory_ids=[{"n": "R1"}, {"n": "R2"}, {"n": "R3"}, {"n": "R4"}],
              context_breakdown={"estimated": True, "total": 67_000, "items": [
                  {"key": "tools", "tokens": 28_000, "pct": 42},
                  {"key": "chat", "tokens": 18_000, "pct": 27},
                  {"key": "system", "tokens": 13_000, "pct": 19},
                  {"key": "rules", "tokens": 8_000, "pct": 12},
              ]},
              timings={"backend_started": now - 1500, "execution_finished": now - 1480})
    history(owner, [("user", "今天把 demo-app 的登录页做掉，顺便给订单接口补集成测试"),
                    ("assistant", "开了两件：T7 做登录页，T8 补订单接口的集成测试。T5 停在模型额度上，等你决定换不换模型。")])

    projects.create(state, projects.new_record(chat_id=CHAT, name="demo-app 账号体系",
                                               goal="注册、登录、找回密码都上线，并有测试覆盖", project_id=PID, now=now - 86400))
    lead = projects.lead_topic_id(CHAT, PID)
    write_topic(state, topic_id=lead, chat_id=CHAT, harness_id="claude", project=projects.project_field(PID, projects.LEAD))
    write_job(state, "k-lead", topic_id=lead, chat_id=CHAT, job_id=41, status="done", model="claude-opus-5-5",
              harness_id="claude", message_id="om_lead_1", started_at=now - 900, finished_at=now - 870,
              input_tokens=340_000, output_tokens=8_500, cache_read_tokens=295_000,
              session_id="demo-lead-session", context_tokens=228_000, session_rebuild_reason="tokens",
              timings={"backend_started": now - 900, "execution_finished": now - 870})
    history(lead, [("user", "这个专项先把登录页做出来"),
                   ("assistant", "目标检查表 4 条：注册、登录、找回密码、测试覆盖。登录页交给 T7；找回密码的邮件模板 T9 已做完，"
                                 "等登录页合进去再一起验。")])

    def topic(tid, number, title, *, member=False, status, rows, harness="claude", model="claude-opus-5-5",
              tokens=(180_000, 6_000), **job):
        write_topic(state, {"topic_id": tid}, topic_id=tid, chat_id=CHAT, harness_id=harness, topic_number=number,
                    origin={"title": title}, workspace_name="demo-app",
                    **({"project": projects.project_field(PID, projects.MEMBER)} if member else {}))
        if member:
            projects.add_member(state, PID, tid)
        write_job(state, f"k-{tid[:6]}", topic_id=tid, chat_id=CHAT, job_id=number * 10, status=status, harness_id=harness,
                  model=model, message_id=f"om_{tid[:6]}", card_message_id=f"om_card_{tid[:6]}",
                  created_at=iso(job.get("started_at", now)), input_tokens=tokens[0], output_tokens=tokens[1],
                  cache_read_tokens=int(tokens[0] * 0.85), **job)
        history(tid, rows)

    t7, t8, t5, t6, t9, t4 = ("7" * 32, "8" * 32, "5" * 32, "6" * 32, "9" * 32, "4" * 32)
    topic(t7, 7, "给 demo-app 加登录页", member=True, status="waiting_user", started_at=now - 420,
          tokens=(860_000, 24_000), session_id="demo-t7-session", context_tokens=529_000, context_window=1_000_000,
          memory_ids=[{"n": "R1"}, {"n": "R2"}, {"n": "R3"}, {"n": "R4"}, {"n": "R5"}],
          context_breakdown={"estimated": True, "total": 529_000, "items": [
              {"key": "tools", "tokens": 270_000, "pct": 51},
              {"key": "chat", "tokens": 140_000, "pct": 26},
              {"key": "system", "tokens": 75_000, "pct": 14},
              {"key": "rules", "tokens": 44_000, "pct": 9},
          ]},
          timings={"backend_started": now - 420, "execution_finished": now - 200},
          rows=[("user", "给 demo-app 加个登录页，邮箱加密码就行"),
                ("assistant", "登录表单和校验写好了，测试也过了。登录成功以后跳到哪里，需要你定一下。")])
    write_json(state / "questions" / "tokdemo0007.json", {
        "token": "tokdemo0007", "chat_id": CHAT, "topic_id": t7, "status": "pending", "created_at": now - 180,
        "job_id": 70, "blocking": True, "question_message_id": "om_q7",
        "questions": [{"id": "after", "header": "登录后", "question": "登录成功以后跳到哪里？",
                       "options": [{"label": "首页（推荐）", "description": "和现在注册成功后一样；选另一个要多记一个跳转参数"},
                                   {"label": "登录前打开的页面", "description": "用户少点一次，但要处理跳转参数"}]}]})
    topic(t8, 8, "给订单接口补集成测试", status="running", started_at=now - 300, harness="codex", model="gpt-6",
          tokens=(240_000, 9_000), rows=[("user", "给订单接口补集成测试，覆盖下单、取消和退款"),
                                        ("assistant", "下单和取消的用例写好了，正在跑全量测试。")])
    topic(t5, 5, "修登录接口的报错", member=True, status="failed", execution_status="failed", failure_code="quota_exhausted",
          started_at=now - 2400, finished_at=now - 2300,
          rows=[("user", "登录接口偶尔报 500，查一下"),
                ("assistant", "复现了：并发登录时会话表有竞争。改到一半，模型服务的额度用完了。")])
    topic(t6, 6, "升级依赖并跑回归", status="done", started_at=now - 3600, finished_at=now - 2500, tokens=(520_000, 14_000),
          rows=[("user", "把依赖升到最新的小版本，跑一遍回归"),
                ("assistant", "**结论**：依赖升级好了，回归全过。\n\n- 升了 12 个包，都是小版本\n- 回归 214 个用例全过")])
    topic(t9, 9, "找回密码的邮件模板", member=True, status="done", started_at=now - 7200, finished_at=now - 6600,
          tokens=(150_000, 8_000), rows=[("user", "写找回密码的邮件模板，中英文各一份"),
                                        ("assistant", "**结论**：两份模板写好了，预览图在产物里。")])
    topic(t4, 4, "整理 README 的安装步骤", status="done", started_at=now - 90000, finished_at=now - 89000,
          rows=[("user", "README 的安装步骤太长了，整理一下"), ("assistant", "**结论**：安装步骤缩成三步，旧的细节挪进了安装文档。")])

    # The project's memory: two lines the owner said (one an answer), one the lead summed up.
    project_memory.add(state, PID, "密码至少 8 位，登录失败 5 次锁 10 分钟", kind="constraint", source="owner", now=now - 80000,
                       origin={"message_id": "om_demo_rule"})
    project_memory.add(state, PID, "登录成功后默认跳首页", kind="decision", source="owner_answer", now=now - 3000,
                       origin={"question": "tokdemo0006"})
    project_memory.add(state, PID, "邮件模板中英文各一份，放在 templates/mail/", kind="fact", source="lead", now=now - 6500)
    record_reads(state, {t9: now - 6000, t4: now - 88000}, now=now)  # Two results read already; T6's not.


def demo_memory(state, now):
    """The one-page 记忆's demo (``--pages memory``): rules of 全局 (yours, one the learner summed up, one put away), a note,
    the project's (the owner's and the lead's) and two more projects', a topic's rule and what waits in 待审核 (a rule that may
    be 全局, one that grants, the weekly look's 反复说的 and 收起建议). Made-up words only, through core/memstore.py."""
    from covey.core import memstore, projects
    t7 = "7" * 32
    for text, title, said, by in (("回复先给结论，再展开原因", "回复先给结论", "owner", "owner"),
                                  ("改完代码先跑相关测试，过了再合并", "改完先跑测试", "owner", "owner"),
                                  ("写文档只写实际有的数据，不写估出来的数", "文档只写实际数据", "owner", "owner"),
                                  ("汇报里不贴整段日志，只贴关键几行", "汇报不贴整段日志", "summary", "learn")):
        memstore.add(state, kind="rule", scope="global", text=text, title=title, said=said, by=by, now=now - 50000,
                     origin={"topic_key": t7, "topic_number": 7, "quote": text})
    gone = memstore.add(state, kind="rule", scope="global", text="周五下午不发版", title="周五下午不发版", now=now - 90000)
    memstore.archive(state, gone.ref, now=now - 80000)
    memstore.add(state, kind="note", scope="global", text="演示环境的网页服务监听在 8080 端口", title="演示环境端口", said="summary",
                 by="learn", now=now - 40000)
    memstore.add(state, kind="rule", scope="project", owner_key=PID, text="发版前先在预发环境跑一遍冒烟", title="发版前跑冒烟",
                 said="summary", by="lead", now=now - 30000)
    for n, (name, text) in enumerate((("demo-app 发布流程", "发布单要写清回滚步骤"), ("demo-app 数据看板", "看板数字以日报口径为准"))):
        pid = f"d3m0e{n}f1a2b3"
        projects.create(state, projects.new_record(chat_id=CHAT, name=name, project_id=pid, now=now - 70000 - n * 9000))
        memstore.add(state, kind="rule", scope="project", owner_key=pid, text=text, now=now - 60000 - n * 9000)
    memstore.add(state, kind="rule", scope="topic", owner_key=t7, text="这个话题只改登录页，不动注册页", title="只改登录页",
                 now=now - 5000)
    # The two kinds of 待审核: a rule held where it was said that may be 全局, and one that grants (in force once accepted).
    held = memstore.add(state, kind="rule", scope="topic", owner_key=t7, text="以后回复都用中文，会话再长也不换成英文",
                        title="以后回复都用中文", now=now - 2000, origin={"topic_key": t7, "topic_number": 7, "quote": "以后回复都用中文吧"})
    memstore.review_put(state, {"type": "learn", "title": "以后回复都用中文", "text": held.text, "items": [held.ref],
                                "quote": "以后回复都用中文吧", "origin": {"topic_key": t7, "topic_number": 7},
                                "suggest": {"kind": "rule", "scope": "global"}}, now=now - 2000)
    memstore.review_put(state, {"type": "learn", "title": "改完直接部署到预发", "text": "演示专项里改完直接部署到预发环境，不用再问",
                                "quote": "以后改完直接部署到预发", "origin": {"topic_key": t7, "topic_number": 7},
                                "suggest": {"kind": "rule", "scope": "project", "project_key": PID, "grant": "deploy"}}, now=now - 1500)
    # 记忆自己长's weekly look (app/memory/memory_weekly.py): what was said again and again (learn with ``repeat``, the rows' words in its
    # quote) and a 收起建议 (archive: the lines it would put away in ``items``).
    memstore.review_put(state, {"type": "learn", "text": "给我解释结论或方案时，先用大白话说清楚", "flags": ["repeat"],
                                "quote": "「能不能大白话给我介绍一下」T7；「用大白话给我解释一下吧」T8；「这个能大白话解释一下么」T9",
                                "origin": {"topic_key": t7, "topic_number": 7}, "suggest": {"kind": "rule", "scope": "global"}},
                        now=now - 1200)
    twice = memstore.add(state, kind="rule", scope="global", text="汇报里只贴关键几行日志，不贴整段", title="汇报只贴关键日志",
                         now=now - 45000)
    memstore.review_put(state, {"type": "archive", "title": "和另一条说的是同一件事",
                                "text": "收起「汇报里只贴关键几行日志，不贴整段」，留下「汇报里不贴整段日志，只贴关键几行」。两条说的是同一件事",
                                "items": [twice.ref], "suggest": {"kind": "rule", "scope": "global"}}, now=now - 1000)


def demo_assist(state, now):
    """辅助模型's demo (T884): the 设置 item's 配置 with its 辅助模型 named Codex, the background calls' latest outcomes
    (core/assist.py, as the calls leave them: 整理专项 refused a login on Codex, 分流 answered by Claude Code) and the 整理专项 item
    after that 整理 failed. Made-up words only; returns the two ``settings`` items."""
    from covey.app import assist
    from covey.app.web import web_settings
    from covey.cards import settings_rows as cards
    from covey.core import assist as records
    from covey.core import web_sync
    for feature, harness, model, code, ms, ago, manual in (
            ("track", "agy", "gemini-4-neon", "timeout", 40100, 40, False), ("tidy", "codex", "gpt-6-astra", "authentication_error", 2100, 120, True),
            ("learn", "codex", "gpt-6-luna", "", 11200, 300, False),
            ("backfill", "codex", "gpt-6-astra", "", 7800, 180, False), ("look", "codex", "gpt-6-luna", "", 5200, 900, True),
            ("candidates", "codex", "gpt-6-luna", "timeout", 30000, 7200, False)):
        records.settle(state, feature=feature, harness=harness, model=model, code=code, ms=ms, manual=manual, now=now - ago)
    row = cards.assist_setting({"options": [(cards.ASSIST_AUTO, cards.ASSIST_WORDS[cards.ASSIST_AUTO]), ("claude", "Claude Code"),
                                            ("codex", "Codex"), ("agy", "Antigravity"),
                                            (cards.ASSIST_NONE, cards.ASSIST_WORDS[cards.ASSIST_NONE])], "current": "codex"})
    harness = {"key": "t_harness", "kind": cards.TOPIC_HARNESS, "label": "Harness", "current": "claude", "text": "Claude Code",
               "options": [{"value": "claude", "text": "Claude Code"}, {"value": "codex", "text": "Codex"}], "editable": True,
               "line": 1}
    def pick(key, kind, label, current, text, options):
        return {"key": key, "kind": kind, "label": label, "current": current, "text": text, "editable": True, "line": 1,
                "options": [{"value": value, "text": words} for value, words in options]}
    main = [pick("harness", cards.HARNESS, "Harness", "agy", "Antigravity", [("agy", "Antigravity"), ("codex", "Codex")]),
            pick("model", cards.MODEL, "模型", "gemini-4-neon", "Gemini 4 Neon", [("gemini-4-neon", "Gemini 4 Neon")]),
            pick("effort", cards.EFFORT, "思考预算", "xhigh", "xhigh", [("high", "high"), ("xhigh", "xhigh")]),
            pick("compact", cards.COMPACT, "压缩阈值", "300000", "30 万", [("300000", "30 万"), ("0", "不压缩")])]
    from covey.cards import proxy_panel as proxy_cards
    proxy_rows = [pick("p_harness", proxy_cards.HARNESS, "Harness", "agy", "Antigravity", [("agy", "Antigravity")]),
                  pick("p_model", proxy_cards.TIER_MODEL, "模型", "gemini-4-neon", "Gemini 4 Neon", [("gemini-4-neon", "Gemini 4 Neon")])]
    contacts = [{"key": f"p2p:ou_demo{n}", "name": name, "kind": kind, "paused": n == 2, "from": ""}
                for n, (name, kind) in enumerate((("演示同事甲", "私聊"), ("演示同事乙", "私聊"), ("演示项目群", "群里 @你")))]
    import base64
    from covey.core import qr
    image = "data:image/png;base64," + base64.b64encode(qr.png(qr.matrix("https://example.com/demo-login"))).decode()
    proxy = {"summary": "开着 · 白名单 3 个 · 暂停 1 个", "enabled": True, "group": "演示 代答", "login_ok": False, "login": "out",
             "login_web": True, "qr": {"state": "waiting", "at": round(now), "until": round(now + 160), "image": image},
             "problems": [], "rows": proxy_rows, "contacts": contacts}
    # ``next`` (T1001): what picking Codex for 新话题 shows at once, before any save comes back (scripts web_latency in its session).
    ahead = {"topic": {"codex": [{**harness, "current": "codex", "text": "Codex"},
                                 pick("t_provider", cards.TOPIC_PROVIDER, "供应商", "acme", "Acme", [("acme", "Acme")]),
                                 pick("t_model", cards.TOPIC_MODEL, "模型", "acme/gpt-6-astra", "gpt-6-astra",
                                      [("acme/gpt-6-astra", "gpt-6-astra")]),
                                 pick("t_effort", cards.TOPIC_EFFORT, "思考预算", "high", "high", [("high", "high"), ("low", "low")])]}}
    # An extension's own section of 配置 (v64): a text row and three selects, as 任意会话的 /agent draws it (T1237: the rows sat
    # in a box measured 0 wide, cut off, the section a tall blank with its name in the middle).
    def choose(label, value, options):
        return {"id": label, "label": label, "kind": "select", "value": value,
                "options": [{"value": key, "label": words} for key, words in options]}
    extension = {"key": "demo_anywhere", "title": "任意会话的 /agent", "note": "在哪个会话里发 /agent 都由你本人身份收到、回在原消息下面",
                 "rows": [{"id": "prefix", "label": "触发词", "kind": "text", "value": "/agent", "hint": "不分大小写，不能用 /stop"},
                          choose("Harness", "claude", [("claude", "Claude Code"), ("codex", "Codex")]),
                          choose("模型", "claude-opus-5-5", [("claude-opus-5-5", "Opus 5.5"), ("claude-sonnet-5-5", "Sonnet 5.5")]),
                          choose("思考预算", "xhigh", [("high", "high"), ("xhigh", "xhigh")])]}
    config = {"summary": "新话题 Claude Code · 管家 Opus 5.5", "topic": {"title": "新话题", "rows": [harness], "note": cards.TOPIC_NOTE},
              "next": ahead, "extensions": [extension],
              "main": {"title": "管家和负责人", "on": True, "rows": main, "note": cards.ROLES_NOTE},
              "assist": {"title": cards.SECTIONS[cards.ASSIST_PART], "note": cards.ASSIST_NOTE,
                         "words": "现在：轻的判断用 Codex · gpt-6-luna，整理用 Codex · gpt-6-astra。",
                         "rows": web_settings.rows_of([row]), "recent": assist.recent(state)},
              "more": [], "more_note": "", "locked": ""}
    settings = {"tabs": [{"key": "config", "label": "模型"}, {"key": "proxy", "label": "代答"}], "feishu": "", "ops": list(web_sync.KINDS),
                "config": config, "proxy": proxy}
    tidy = {"proposals": [], "running": None, "updated_at": now,
            "last_run": {"run": "demo-run", "state": "failed", "why": "Codex 登录失效或没有权限", "why_code": "authentication_error",
                         "via": "codex", "model": "gpt-6-astra", "retry": False, "origin": "web", "at": now - 120,
                         "progress": {"done": 0, "total": 0, "current": ""}}}
    return [web_sync.item("settings", web_sync.SETTINGS_KEY, settings), web_sync.item("settings", web_sync.TIDY_KEY, tidy)]


def demo_devices(state, now, scratch):
    """工作空间's demo (路径与设备, data contract v50): five made-up machines as the Bridge records them -- the node registry, each node's
    link, latest sample and a day of minute rows (core/nodes.py's writers) -- and a devices.json under ``scratch`` (COVEY_DEVICES on):
    本机; gpu-a, a training machine whose memory is tight; mini, a Mac whose CPU its node measures only from three hours ago;
    nas, watched only and offline for 40 minutes; idle, a container using 0.6 GiB of 230 GiB. Returns the 设置 parts ``nodes`` and
    ``repos`` (app/web/web_panels.py nodes_tab, as the Bridge builds them)."""
    import math
    from covey.app.web import web_panels
    from covey.core import nodes
    from covey.core.state import write_json
    gib = 1 << 30
    machines = {  # alias: (title, cores, memory limit, disk total, cpu(minute ago), mem, disk, offline minutes)
        nodes.LOCAL: ("本机", 56.0, 230 * gib, 491 * gib, lambda m: 14 + 9 * math.sin(m / 37) + (22 if 300 < m < 330 else 0),
                      lambda m: 62 + 6 * math.sin(m / 180), lambda m: 48.0, 0),
        "gpu-a": ("训练机", 96.0, 1024 * gib, 3500 * gib, lambda m: 58 + 30 * math.sin(m / 23) ** 2, lambda m: 70 + 17 * (1 - m / 1440),
                  lambda m: 71.5, 0),
        "mini": ("Mac mini", 18.0, 64 * gib, 926 * gib, lambda m: None if m > 180 else 3 + 2 * math.sin(m / 9), lambda m: 26.0,
                 lambda m: 8.3, 0),
        "nas": ("家里 NAS", 4.0, 8 * gib, 16000 * gib, lambda m: 6 + 3 * math.sin(m / 50), lambda m: 41.0, lambda m: 77.0, 40),
        "idle": ("测试机", 56.0, 230 * gib, 491 * gib, lambda m: 0.1, lambda m: 0.2, lambda m: 14.0, 0),
    }
    registry = {}
    for alias, (title, cores, limit, total, cpu, mem, disk, off) in machines.items():
        registry[alias] = {"title": title, "key_sha256": "0" * 64, "joined_at": now - 30 * 86400, "via": "paste", "info": {}}
        heard = now - off * 60
        nodes.write_link(state, alias, connected=not off, heard=heard)
        start = int(now // 60) * 60 - 1440 * 60
        folder = nodes.node_dir(state, alias) / "minutes"
        for t in range(start, int(heard // 60) * 60, 60):
            ago = (now - t) / 60
            used = mem(ago)
            nodes.append_line(folder / ("%s.jsonl" % nodes.day(t)),
                              {"t": t, "n": 6, "cpu": None if cpu(ago) is None else round(cpu(ago), 1), "mem": round(used, 1),
                               "disk": {"/": round(disk(ago), 1)}})
        last_cpu, last_mem = cpu(off), mem(off)
        write_json(nodes.node_dir(state, alias) / "latest.json",
                   {"t": heard - 5, "got": heard - 5, "mem": {"pct": round(last_mem, 1), "used": int(limit * last_mem / 100), "limit": limit},
                    "cpu": {"cores": cores, **({} if last_cpu is None else {"pct": round(last_cpu, 1)})},
                    "disk": [{"path": "/", "pct": disk(off), "free": int(total * (1 - disk(off) / 100)), "total": total}]})
    write_json(nodes.nodes_dir(state) / "registry.json", {"schema": 1, "nodes": registry})
    devices_file = scratch / "devices.json"
    devices_file.write_text(json.dumps({"schema": 1, "devices": {
        "gpu-a": {"title": "训练机", "ssh": {"host": "gpu-a"}, "access": "write", "note": "跑训练和评测"},
        "mini": {"title": "Mac mini", "ssh": {"host": "mini"}, "access": "read", "note": "打包 iOS"},
        "idle": {"title": "测试机", "ssh": {"host": "idle", "options": ["-p", "2222"]}, "access": "write", "note": "个人测试机"},
        "nas": {"title": "家里 NAS", "access": "read", "note": "只看状况"}}}, ensure_ascii=False))  # No ssh: watched only.
    os.environ.update({"COVEY_DEVICES": "1", "COVEY_DEVICES_FILE": str(devices_file)})
    for alias, ok, ago in (("gpu-a", True, 60), ("mini", True, 300), ("idle", True, 30)):
        write_json(state / "devices" / alias / "health.json", {"at": now - ago, "ok": ok})
        write_json(state / "devices" / alias / "profile.json", {"check": {"at": now - 15 * 3600, "ok": True, "text": "体检通过", "steps": 3}})
    repos = {
        "home": {"tail": "work"},
        "items": [
            {"name": "demo-app", "tail": "work/demo-app", "note": "演示 Web 应用（登录与订单）",
             "status": "active", "write_mode": "worktree", "branch": "main", "rules": ["AGENTS.md"],
             "kind": "git", "device": "", "last_used": int(now - 300), "live_topics": 2},
            {"name": "docs-site", "tail": "work/docs-site", "note": "产品与接口文档站",
             "status": "active", "write_mode": "worktree", "branch": "main", "rules": ["README.md"],
             "kind": "git", "device": "", "last_used": int(now - 7200), "live_topics": 0},
            {"name": "eval-suite", "tail": "work/eval-suite", "note": "模型评测与回归脚本",
             "status": "active", "write_mode": "worktree", "branch": "main", "rules": ["AGENTS.md"],
             "kind": "git", "device": "gpu-a", "last_used": int(now - 1800), "live_topics": 1},
            {"name": "ios-client", "tail": "work/ios-client", "note": "iOS 端打包仓库",
             "status": "readonly", "write_mode": "worktree", "branch": "main", "rules": [],
             "kind": "git", "device": "mini", "last_used": int(now - 36000), "live_topics": 0},
        ],
        "worktrees": {"total": 2, "prunable": []},
        "devices": [{"alias": "gpu-a", "title": "训练机", "access": "write"},
                    {"alias": "mini", "title": "Mac mini", "access": "read"},
                    {"alias": "idle", "title": "测试机", "access": "write"}],
    }
    return {"nodes": web_panels.nodes_tab(state, None, now), "repos": repos}


def demo_rules(state, now, scratch):
    """角色规则's demo (data contract v57): a home Covey made under ``scratch`` (the standard part and two lines of its own), a lead's
    addition of two lines with one kept copy before it. Returns (the 设置 item's ``home`` part, the ``home_files`` item) as
    app/web/web_settings.py builds them."""
    from covey.app.memory import rule_layers
    from covey.core import home as homes, home_files, role_rules
    home = scratch / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "AGENTS.md").write_text(homes.AGENTS_TEXT + "\n- 数据放挂载盘，不写系统盘。\n- 代码搜索排除 *-data/。\n", encoding="utf-8")
    role_rules.save(state, "lead", "- 交付线上资产时附完整链接。", now=now - 3 * 86400)
    role_rules.save(state, "lead", "- 交付飞书文档、在线看板、合并请求这类线上资产时，逐项附完整可点击链接并写一句用途。\n"
                                   "- 估工期给区间，不给单点。", now=now - 86400)
    reader = home_files.Reader()
    item = home_files.files(state, home, reader)
    agents = item["agents"]
    item["roles"] = rule_layers.roles(state, agents=agents["text"], own=agents["own"])
    return home_files.page(state, home, reader), item


def demo_usage(state, now):
    """用量 (T1010): six weeks of turns, more on workdays, over the demo's topics, the butler, the project's lead, a 代答 topic and
    one more topic, on Opus 5.5 and Sonnet 5.5 (Claude Code) and GPT-6 and GPT-6 Luna (Codex), so the 用量 page has days to pick
    and topics, projects, models and Harnesses to rank. Seeded: the same picture each run."""
    import random

    from covey.core import projects
    from covey.core.butler import butler_topic_id
    sys.path[:0] = [str(REPO / "tests")]
    from support.records import write_job, write_topic
    rng = random.Random(1010)
    t3, t2 = "3" * 32, "2" * 32
    write_topic(state, topic_id=t3, chat_id=CHAT, harness_id="codex", topic_number=3, origin={"title": "压测下单接口并出报告"},
                workspace_name="demo-app")
    write_topic(state, topic_id=t2, chat_id=CHAT, harness_id="claude", topic_number=2, origin={"title": "李四 · 私聊"}, proxy={"chat": "oc_demo_peer"})
    who = [(butler_topic_id(CHAT), "claude", "claude-opus-5-5", 5), (projects.lead_topic_id(CHAT, PID), "claude", "claude-opus-5-5", 3),
           ("7" * 32, "claude", "claude-opus-5-5", 4), ("8" * 32, "codex", "gpt-6", 3), ("5" * 32, "claude", "claude-sonnet-5-5", 2),
           ("6" * 32, "claude", "claude-opus-5-5", 2), ("9" * 32, "codex", "gpt-6-luna", 1), ("4" * 32, "claude", "claude-sonnet-5-5", 1),
           (t3, "codex", "gpt-6", 2), (t2, "claude", "claude-sonnet-5-5", 2)]
    start = time.localtime(now)
    n = 0
    for back in range(1, 42):
        day = time.mktime((start.tm_year, start.tm_mon, start.tm_mday - back, 10, 0, 0, 0, 0, -1))
        busy = 1.0 if time.localtime(day).tm_wday < 5 else 0.35
        for topic, harness, model, weight in who:
            for _ in range(sum(1 for _ in range(weight) if rng.random() < 0.45 * busy)):
                n += 1
                at = day + rng.randint(0, 11 * 3600)
                tokens = int(rng.lognormvariate(12.6, 0.8))
                write_job(state, f"k-u{n}", topic_id=topic, chat_id=CHAT, job_id=1000 + n, status="done", harness_id=harness, model=model,
                          created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(at)), input_tokens=tokens,
                          cache_read_tokens=int(tokens * rng.uniform(0.75, 0.93)), output_tokens=int(tokens * 0.03))
    return n


def demo_quota(state, now):
    """账号与额度's demo (T974): the quota snapshots under ``<state>/quota/`` (core/quota.py Store) as the sources leave them -- a
    gateway pool of six with A4 spent on its week (its 5-hour window untouched, 100% left) and A1 idle half an hour, agy's two
    accounts, a command source whose last reads failed 50 minutes ago and one of models each with its own daily quota (``pooled``
    false: one spent until midnight) -- and the ``quota`` item app/web/web_quota.py makes of them. Made-up names only."""
    from covey.app.web import web_quota
    from covey.core import quota, web_sync
    store = quota.Store(state)

    def win(kind, label, used, reset=None, checked=None, ceiling=None):
        row = {"kind": kind, "label": label, "used": used, "checked_at": now - 60 if checked is None else checked}
        row.update({k: v for k, v in (("resets_at", reset), ("ceiling", ceiling)) if v is not None})
        return row

    hour, day = 3600, 86400
    pool = [("A1", "ok", None, 0.0, None, 0.91, now + 1.8 * day, now - 25 * 60),
            ("A2", "ok", None, 0.56, now + 1.5 * hour, 0.55, now + 5 * day, None),
            ("A3", "ok", None, 0.20, now + 3.5 * hour, 0.25, now + 6.4 * day, None),
            ("A4", "spent", now + 2.1 * day, 0.0, None, 0.99, now + 2.1 * day, None),
            ("A5", "ok", None, 0.27, now + 2.7 * hour, 0.94, now + 2.8 * day, None),
            ("A6", "ok", None, 0.75, now + 0.2 * hour, 0.10, now + 6.8 * day, None)]
    accounts = [{"alias": alias, "state": state_, "available_at": back,
                 "windows": [win("5h", "5 小时", five, five_reset, checked, 0.98), win("7d", "周", week, week_reset, checked, 0.99),
                             win("7d", "Fable 周", round(week / 2, 2), week_reset, now - 4 * hour)]}
                for alias, state_, back, five, five_reset, week, week_reset, checked in pool]
    store.saved("gateway-demo", "gateway", quota.parse({
        "schema": 1, "title": "Claude 网关", "collected_at": now - 20, "ttl": 600, "link": "https://ops.example.com/",
        "pool": {"usable": 5, "total": 6, "next_available_at": None}, "accounts": accounts}), title="Claude 网关", now=now - 20)
    for group, recent in (("gemini", ["主号"]), ("3p", [])):
        store.saved(f"agy.{group}", "agy", quota.parse({"schema": 1, "collected_at": now - 30, "ttl": 600, "accounts": [
            {"alias": "主号", "state": "ok", "active": True, "windows": [win("5h", "5 小时", 0.09, now + 2 * hour, now - 600),
                                                                      win("7d", "周", 0.61, now + 4.6 * day, now - 600)]},
            {"alias": "副号", "state": "ok", "windows": [win("7d", "周", 0.0, now + 7 * day, now - 600)]}]}),
            title=f"agy · {group}", now=now - 30, group=group, switched=None, recent=recent)
    store.saved("vps", "command", quota.parse({"schema": 1, "title": "我的 VPS", "collected_at": now - 50 * 60, "ttl": 600,
                                               "accounts": [{"alias": "V1", "state": "ok",
                                                             "windows": [win("5h", "5 小时", 0.3, now + hour)]}]}),
                title="我的 VPS", now=now - 50 * 60)
    store.failed("vps", "command", "连不上：URLError", title="我的 VPS", now=now - 60)
    midnight = now + 9.5 * hour  # Each model's own daily quota, reset at the same hour: none stands in for another.
    store.saved("models-daily", "command", quota.parse({
        "schema": 1, "title": "模型额度", "collected_at": now - 40, "ttl": 900, "pooled": False, "accounts": [
            {"alias": "pro-model", "state": "ok", "windows": [win("day", "今日", 0.86, midnight, now - 40)]},
            {"alias": "flash-model", "state": "ok", "windows": [win("day", "今日", 0.4, midnight, now - 40)]},
            {"alias": "vision-model", "state": "spent", "available_at": midnight,
             "windows": [win("day", "今日", 1.0, midnight, now - 40)]}]}), title="模型额度", now=now - 40)
    # What sources add of their own (data contract v84): a warning with a good reading, a degraded read that keeps the last
    # reading (stale), and a source that degraded on its first read with only a console link and a long warning.
    daily = {"schema": 1, "collected_at": now - 50, "ttl": 600, "pooled": False, "accounts": [
        {"alias": "每日 Token（500M）", "state": "ok", "windows": [win("day", "每日额度", 0.23, midnight, now - 50)]}]}
    store.saved("token-probe", "command", quota.parse({**daily, "title": "令牌额度", "status": "ok",
                                                      "warning": "令牌 1 小时后过期，记得续签"}), title="令牌额度", now=now - 50)
    store.saved("daily-token", "command", quota.parse({**daily, "title": "每日额度", "collected_at": now - 12 * 60}),
                title="每日额度", now=now - 12 * 60)
    store.degraded("daily-token", "command", "额度接口 503，先显示上次的读数", title="每日额度", now=now - 50)
    store.degraded("console-only", "command", "额度接口暂时不可用（HTTP 503），先去控制台看今天用了多少；接口恢复后这里会自动换成读数",
                   title="团队额度", snapshot=quota.parse({"schema": 1, "collected_at": now - 50, "ttl": 600, "accounts": [],
                                                       "link": "https://console.example.com/quota"}), now=now - 50)
    return [web_sync.item("settings", web_sync.QUOTA_KEY, web_quota.view(state, now))]


def demo_groups(state, now):
    """群里的话题 (v61): three topics of a made-up group a group's @ opened, two the owner's (one asking, one running) and one a
    colleague's with a result not seen, and the group's name and the colleague's in its record (core/spaces.py note_group)."""
    from support.records import write_job, write_topic
    from covey.core import spaces
    from covey.core.history_storage import append_history
    from covey.core.state import write_json
    spaces.note_group(state, GROUP, title="评测对齐群", names={"ou_demo_member": "张三"})
    rows = (("b" * 32, 12, "出本周评测周报", "waiting_user", "ou_demo_owner", "@Covey 出本周评测周报，按模型分组", "数据都拉齐了，周报的对比基线用哪一周需要你定。"),
            ("c" * 32, 11, "核对打分口径和人工标注的差异", "running", "ou_demo_owner", "@Covey 对一下自动打分和人工标注差在哪", "正在逐条比对 300 条样本。"),
            ("d" * 32, 13, "排查训练任务 OOM", "done", "ou_demo_member", "@Covey 训练任务一到第 2 个 epoch 就 OOM，帮看下",
             "**结论**：数据加载开了 32 个进程，每个都缓存了整份词表；改成 8 个后不再 OOM。"))
    for i, (tid, number, title, status, sender, said, answer) in enumerate(rows):
        started = now - 600 - i * 60
        write_topic(state, {"topic_id": tid}, topic_id=tid, chat_id=GROUP, harness_id="claude", topic_number=number, origin={"title": title},
                    workspace_name="demo-app")
        write_job(state, f"k-{tid[:6]}", topic_id=tid, chat_id=GROUP, job_id=number * 10, status=status, harness_id="claude", model="claude-opus-5-5",
                  message_id=f"om_{tid[:6]}_0", card_message_id=f"om_card_{tid[:6]}", sender_id=sender,
                  created_at=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)), started_at=started,
                  **({"finished_at": now - 200} if status == "done" else {}))
        append_history(state / "topics" / tid / "history.jsonl", "user", said, {"message_id": f"om_{tid[:6]}_0", "sender_id": sender})
        append_history(state / "topics" / tid / "history.jsonl", "assistant", answer, {})
    write_json(state / "questions" / "tokdemo0012.json", {
        "token": "tokdemo0012", "chat_id": GROUP, "topic_id": "b" * 32, "status": "pending", "created_at": now - 240, "job_id": 120,
        "blocking": True, "question_message_id": "om_q12",
        "questions": [{"id": "base", "header": "对比基线", "question": "周报的对比基线用哪一周？",
                       "options": [{"label": "上一周（推荐）", "description": "和往常一样"}, {"label": "上线前那一周", "description": "看上线前后的变化"}]}]})


def demo_pins(state, now) -> None:
    """置顶 (v59, T1173): T6 and T4 (最近话题) and T9 (the project's), pinned in that order, for ``pins`` and ``pinlist``."""
    from covey.core import topic_pins
    for n, tid in enumerate(("6" * 32, "9" * 32, "4" * 32)):
        topic_pins.set_pin(state, CHAT, tid, True, now=now - 3600 + n)


def demo_rail(state, now):
    """The 看板's right rail with all its parts (T973): a 定时回看 of T8 in 40 minutes with an optional conditional check
    (core/revisits.py's record, as the Bridge writes it); its 额度 is demo_quota's, pushed with it."""
    from covey.core import revisits
    from covey.core.state import write_json
    t8 = "8" * 32
    armed = revisits.armed(
        t8, CHAT,
        {"minutes": 40, "look": "全量测试跑完没有",
         "check": {"run": ["test", "-f", "/absolute/work/demo-app/.ci-done"], "every": 5}},
        by="demo-job-8", round_=1, now=now,
    )
    write_json(revisits.path(state, t8), {"schema_version": 1, **armed})


def demo_drafts(state, now):
    """Two 代发 drafts of T7 that wait for the owner (core/owner_send.py's records, as app/proxy/owner_send.py writes them): one to a
    person with a long text, one that did not go out, to a group with a long name and a text without a space (a link)."""
    from covey.core import owner_send
    t7 = "7" * 32
    for n, (to, status, text) in enumerate((
            ("李雷", "drafted", "李雷你好，我们想在下周三之前把登录页的灰度放到 30%，想先确认一下你们那边的监控和回滚预案，"
                               "以及发布窗口能不能挪到下午两点以后，麻烦看一下"),
            ("登录页灰度发布协调群（产品、测试、运维、客服）", "unsent",
             "https://example.invalid/demo-app/release/2026-12/login-page/gray-30-percent/checklist-and-rollback-plan"))):
        owner_send.write(state, {"id": f"{n + 1:032x}", "ref": f"demo-{n}", "status": status, "topic_id": t7, "chat_id": CHAT,
                                 "to": {"name": to}, "to_label": to, "text": text, "why": "演示", "created_at": now - 600 + n * 60,
                                 "updated_at": now - 600 + n * 60, "history": [[status, now - 600 + n * 60, ""]]})


def demo_schedules(state, now):
    """周期任务 (T991): one on workdays, one on Fridays turned off, one every 2 hours (each goes to the butler, who routes it); their runs as the
    Bridge writes them (core/schedules.py's records). Returns the ``schedules`` item, pushed as the Bridge pushes it."""
    from unittest import mock

    from covey.app.panels import schedules
    from covey.core import butler, schedules as records, web_sync
    from covey.core.state import write_json

    def made(title, prompt, rule, runs=(), **fields):
        record = {**records.made(CHAT, title, prompt, records.rule_of(rule), by="web", now=now), "created_at": now - 7 * 86400,
                  **fields}
        record["runs"] = list(runs)
        write_json(records.path(state, record["id"]), {"schema_version": 1, **record})
    day = 86400
    last = records.latest(records.rule_of({"every": "workday", "at": "09:00"}), now)
    made("晨会前过一遍", "每个工作日早上把昨晚没做完的话题过一遍：哪些在等我回答、哪些停住了，各一句话列给我；没有就说没有。",
         {"every": "workday", "at": "09:00"},
         runs=[{"at": last, "fired_at": last + 3, "state": records.SKIPPED, "why": "上一次（昨天 09:00）还没跑完，这一次跳过"},
               {"at": last - day, "fired_at": last - day + 2 * 3600, "state": records.FAILED, "why": "提醒消息没发出去",
                "late": True, "missed": 2}])
    made("周报", "汇总本周 T6 的进展：做完了什么、还差什么、下周先做什么，写成五行以内发给我。",
         {"every": "week", "at": "17:00", "days": [5]}, enabled=False, next_at=None)
    made("看训练曲线", "看 demo-app 的训练 loss 和验证集准确率，比上次差了就说哪里不对。",
         {"every": "hours", "at": "09:00", "hours": 2})
    check_rule = records.rule_of({"every": "check", "minutes": 5})
    check_spec = records.check_of({"run": ["curl", "-fsS", "https://status.example.com/ci/green"]}, 5)
    rec = {**records.made(CHAT, "主干 CI 变绿后汇总",
                          "检查本次主干回归的测试报告，把通过率和性能变化整理成三行发给我。",
                          check_rule, by="web", now=now, check=check_spec),
           "created_at": now - 3 * 86400}
    write_json(records.path(state, rec["id"]), {"schema_version": 1, **rec})
    with mock.patch.object(butler, "enabled", return_value=True):
        return [web_sync.item("settings", web_sync.SCHEDULES_KEY, schedules.view(state, CHAT, now))]


def demo_scale_items(now):
    """Build realistic scale sync items (500 topics, 50 projects, 1000 butler turns, 1 running topic with 200 steps)
    using made-up demo words only; additive on top of ``demo_state`` (6 topics, 1 project)."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from covey.core import web_sync
    from covey.core.butler import butler_topic_id

    items = []
    butler_id = butler_topic_id(CHAT)
    proj_ids = [PID]
    extra_projects = SCALE_COUNTS["projects"] - 1
    extra_topics = SCALE_COUNTS["topics"] - 6
    member_buckets = {PID: ["7" * 32, "5" * 32, "9" * 32]}
    for idx in range(1, extra_projects + 1):
        pid = f"scproj{idx:06x}"
        proj_ids.append(pid)
        member_buckets[pid] = []

    # 1. 494 个补充话题（含 1 个 200 步在跑话题 SCALE_RUNNING_ID），连同 demo_state 原有 6 个凑满 500 个话题
    running_start = now - 960
    running_steps = []
    kinds = ("read", "search", "edit", "command", "think")
    for step_idx in range(121, SCALE_COUNTS["running_steps"] + 1):
        st_at = running_start + (step_idx - 120) * 8
        is_last = step_idx == SCALE_COUNTS["running_steps"]
        dur = 42 if step_idx % 23 == 0 else 5
        running_steps.append({
            "id": f"sc-step-{step_idx}",
            "kind": kinds[step_idx % len(kinds)],
            "label": f"执行演示检查步骤 #{step_idx}",
            "started_at": st_at,
            **({} if is_last else {"ended_at": st_at + dur}),
            "status": "running" if is_last else "done",
        })
    running_notes = [
        {
            "id": f"sc-note-{n}",
            "at": running_start + n * 30,
            "text": f"已完成第 {n} 段演示校验，正在推进下一批模块检查。",
        }
        for n in range(1, 21)
    ]
    running_topic = {
        "number": 503,
        "title": "大样本 200 步长任务稳定性压测话题",
        "project_key": proj_ids[1],
        "state": "在做",
        "tone": "running",
        "board": "running",
        "workspace": "demo-app",
        "harness": "claude",
        "harness_title": "Claude Code",
        "actions": ["steer", "rewind", "compact"],
        "model": "claude-opus-5-5",
        "model_name": "Opus 5.5",
        "updated_at": now - 5,
        "started_at": running_start,
        "unseen": False,
        "kind": "topic",
        "round": 2,
        "last_seq": 2,
        "progress": {"phase": "跑全量回归", "plan_done": 199, "plan_total": 200},
        "queued_jobs": [
            {"job_id": "9001", "message_id": "web-scale-q1", "text": "跑完后顺手检查窄屏标题栏", "created_at": now - 20},
            {"job_id": "9002", "message_id": "web-scale-q2", "text": "汇总首屏位移指标并输出清单", "created_at": now - 10},
        ],
    }
    member_buckets[proj_ids[1]].append(SCALE_RUNNING_ID)
    items.append(web_sync.item("topic", SCALE_RUNNING_ID, running_topic))
    items.append(web_sync.item("turn", f"{SCALE_RUNNING_ID}:1", {
        "topic_key": SCALE_RUNNING_ID, "seq": 1, "role": "owner", "status": "done",
        "body": "帮我跑完 200 步演示回归并核查每个模块的边界表现。", "started_at": running_start - 5, "ended_at": running_start - 5,
    }))
    items.append(web_sync.item("turn", f"{SCALE_RUNNING_ID}:2", {
        "topic_key": SCALE_RUNNING_ID, "seq": 2, "role": "agent", "status": "running", "job_id": "8801",
        "body": "正在按模块顺序执行 200 步演示检查，已完成前 199 步。",
        "started_at": running_start,
        "steps": running_steps,
        "total_steps": SCALE_COUNTS["running_steps"],
        "progress_notes": running_notes,
    }))

    for i in range(1, extra_topics):
        tid = f"sc{i:030x}"
        num = 10 + i
        proj_key = proj_ids[1 + (i % extra_projects)] if i % 5 != 0 else ""
        if proj_key:
            member_buckets[proj_key].append(tid)
        age = 60 + i * 3600
        if i <= 3:
            state, tone, board, unseen = "在做", "running", "running", False
        elif i <= 9:
            state, tone, board, unseen = "等你", "waiting", "waiting", False
        elif i <= 18:
            state, tone, board, unseen = "停住了", "stopped", "stopped", False
        elif i <= 36:
            state, tone, board, unseen = "做完", "result", "done", True
        elif i % 11 == 0:
            state, tone, board, unseen = "已停止", "cancelled", "done", False
        else:
            state, tone, board, unseen = "做完", "done", "done", False
        harness = "codex" if i % 3 == 0 else "claude"
        model = "gpt-6" if harness == "codex" else "claude-opus-5-5"
        body = {
            "number": num,
            "title": f"演示模块 #{num} 接口校验与回归整理",
            "project_key": proj_key,
            "state": state,
            "tone": tone,
            "board": board,
            "workspace": "demo-app",
            "harness": harness,
            "harness_title": TITLES[harness],
            "actions": ["steer", "rewind"],
            "model": model,
            "model_name": "GPT-6" if harness == "codex" else "Opus 5.5",
            "updated_at": now - age,
            "started_at": now - age - 300,
            "unseen": unseen,
            "kind": "topic",
            "round": 1 + (i % 4),
            "last_seq": 2 if i <= 20 else 0,
            **({"pinned_at": now - i * 10} if i <= 4 else {}),
            "latest": f"第 {num} 号演示话题的最新进展摘要，确认基础流程正常。",
            "latest_role": "agent",
        }
        items.append(web_sync.item("topic", tid, body))
        if i <= 20:
            items.append(web_sync.item("turn", f"{tid}:1", {
                "topic_key": tid, "seq": 1, "role": "owner", "status": "done",
                "body": f"请检查演示模块 #{num} 的主要路径。", "started_at": now - age - 200, "ended_at": now - age - 200,
            }))
            items.append(web_sync.item("turn", f"{tid}:2", {
                "topic_key": tid, "seq": 2, "role": "agent", "status": "running" if tone == "running" else "done",
                "body": f"已完成演示模块 #{num} 的例行核对，结论清晰。", "started_at": now - age - 180,
                **({} if tone == "running" else {"ended_at": now - age}),
            }))

    # 2. 49 个补充专项 + 对应负责人主话题（凑满 50 专项）
    for idx in range(1, extra_projects + 1):
        pid = proj_ids[idx]
        lead_key = f"sclead{idx:026x}"
        p_age = idx * 43200
        if idx <= 34:
            p_status, p_reason = "在做", ""
        elif idx <= 38:
            p_status, p_reason = "停住了", "达到演示轮次护栏上限"
        else:
            p_status, p_reason = "做完", ""
        items.append(web_sync.item("topic", lead_key, {
            "number": 0, "title": f"演示专项 {idx:02d} 负责人", "project_key": pid, "state": "空闲", "tone": "idle",
            "workspace": "demo-app", "harness": "claude", "harness_title": "Claude Code", "actions": ["steer"],
            "model": "claude-opus-5-5", "model_name": "Opus 5.5", "updated_at": now - p_age, "started_at": now - p_age - 600,
            "unseen": False, "kind": "lead", "round": 1, "last_seq": 0,
        }))
        items.append(web_sync.item("project", pid, {
            "title": f"demo-app 演示专项 {idx:02d}",
            "goal": f"推进第 {idx:02d} 组模块重构、补齐回归测试并保持首屏稳定",
            "status": p_status,
            "status_reason": p_reason,
            "lead_topic_key": lead_key,
            "topic_keys": member_buckets[pid],
            "memory": [],
            "memory_version": "1",
            "library": [],
            "started_at": now - p_age - 86400,
            "updated_at": now - p_age,
        }))

    # 3. 1000 轮管家对话（seq 1..1000，交替 owner / agent，覆盖最近 14 天）
    butler_n = SCALE_COUNTS["butler_turns"]
    for seq in range(1, butler_n + 1):
        role = "owner" if seq % 2 == 1 else "agent"
        at = now - (butler_n - seq) * 900 - 30
        body = (f"请帮忙查看演示批次 #{(seq + 1) // 2} 的推进状态。" if role == "owner"
                else f"演示批次 #{seq // 2} 已核对完毕，关键任务均在按计划推进。")
        items.append(web_sync.item("turn", f"{butler_id}:{seq}", {
            "topic_key": butler_id, "seq": seq, "role": role, "status": "done",
            "body": body, "started_at": at, "ended_at": at + 12,
        }))
    items.append(web_sync.item("topic", butler_id, {
        "number": 0, "title": "管家", "project_key": "", "state": "空闲", "tone": "idle",
        "workspace": "demo-app", "harness": "claude", "harness_title": "Claude Code", "actions": ["steer"],
        "model": "claude-opus-5-5", "model_name": "Opus 5.5", "updated_at": now - 15,
        "started_at": now - butler_n * 900, "unseen": False, "kind": "butler",
        "round": butler_n // 2, "last_seq": butler_n,
    }))
    return items


def demo_stress(now):
    """手机矩阵的压力夹具（--stability 第二段，docs/testing.md 手机矩阵）：真实使用里把手机页面撑坏过的几种结构，演示的字，
    直接做成同步条目推上去（轮次的起止时间要分散在 18 天里，经 Covey 的记录写不出来）：
    一个 40 字的专项和它名字一样长的负责人，成员话题的轮次铺满 18 天（简报的日期条一天一项，手机上约 988px），两个话题在同一刻
    刚做完（时间轴末端的两个勾叠在一起）；一个回答带 30 列的表、原样的 Markdown 链接和凑齐的回答底栏（用时、用量、配置）；
    一个在跑 200 步、步骤里是很长的命令的话题；看板「在做」长短标题混在一起的几个在跑话题（``STRESS_RUNNING``）；
    换配置要的模型目录（设置里的 ``launch``）和话题的 ``config``。"""
    from covey.core import web_sync
    hour, day = 3600, 86400
    items = []
    started = now - STRESS_DAYS * day
    lead_key = "f" * 32
    ran = {"harness": "Claude Code", "provider": "Anthropic", "model": "Opus 5.5", "effort": "xhigh", "workspace": "demo-app"}

    def topic(key, number, title, *, project="", tone="done", state="做完", updated=now, begun=started, **more):
        items.append(web_sync.item("topic", key, {
            "number": number, "title": title, "project_key": project, "state": state, "tone": tone,
            "board": {"running": "running", "waiting": "waiting", "stopped": "stopped"}.get(tone, "done"),
            "workspace": "demo-app", "harness": "claude", "harness_title": TITLES["claude"], "model": "claude-opus-5-5",
            "model_name": "Opus 5.5", "actions": ["steer", "switch", "rewind"], "updated_at": updated, "started_at": begun,
            "unseen": False, "kind": "topic", "round": 1, "last_seq": 0,
            "config": dict(STRESS_CONFIG), **more}))

    def turn(key, seq, role, body, at, seconds, **more):
        items.append(web_sync.item("turn", f"{key}:{seq}", {
            "topic_key": key, "seq": seq, "role": role, "status": more.pop("status", "done"), "body": body,
            "started_at": at, **({} if seconds is None else {"ended_at": at + seconds, "seconds": seconds}), **more}))

    # 1. 40 字的专项：成员话题的轮次铺满 18 天，两个话题同一刻刚做完
    members = [f"e{n:031x}" for n in range(1, 7)]
    items.append(web_sync.item("topic", lead_key, {
        "number": 0, "title": f"{STRESS_PROJECT}负责人", "project_key": STRESS_PID, "state": "空闲", "tone": "idle",
        "workspace": "demo-app", "harness": "claude", "harness_title": TITLES["claude"], "actions": ["steer", "switch"],
        "model": "claude-opus-5-5", "model_name": "Opus 5.5", "updated_at": now - 600, "started_at": started, "unseen": False,
        "kind": "lead", "round": 3, "last_seq": 4, "config": dict(STRESS_CONFIG)}))
    turn(lead_key, 1, "owner", "这个专项先把手机端门禁和红灯基线做出来", started + 300, None)
    turn(lead_key, 2, "agent", "目标检查表 3 条：静态规则、手机矩阵、改造前截图。第一条交给 T61，后两条交给 T62。", started + 360, 240,
         usage={"input": 420_000, "output": 9_000, "cache_read": 380_000, "total": 429_000}, ran_with=ran, speed=61)
    for n, key in enumerate(members):
        done = n >= 4  # 最后两个：同一刻刚做完
        end = now - 120 if done else now - (5 - n) * 3 * day
        topic(key, 61 + n, f"手机矩阵第 {n + 1} 组：{'键盘态阅读区' if n % 2 else '弹窗确认键避让'}", project=STRESS_PID,
              updated=end, begun=started + n * day)
        for d in range(0, STRESS_DAYS, 3):  # 每三天一轮，起点错开，日期条每天都有
            at = started + (d + n % 3) * day + 2 * hour
            if at >= end:
                break
            turn(key, 1 + d, "owner" if d == 0 else "agent", f"第 {d + 1} 天的进展：量了一遍，记下红灯。", at, None if d == 0 else 1800)
        turn(key, 99, "agent", "**结论**：这一组量完了。", end - 90, 90)
    items.append(web_sync.item("project", STRESS_PID, {
        "title": STRESS_PROJECT, "goal": "手机端大重构之前先把自动化尺子造好，量出现状红灯并存好改造前的截图",
        "status": "在做", "status_reason": "", "lead_topic_key": lead_key, "topic_keys": members, "memory": [], "memory_version": "1",
        "library": [], "started_at": started, "updated_at": now - 120,
        "checklist": [{"id": f"c{i}", "criterion": words, "topic": members[i - 1], "state": state, "at": now - i * day}
                      for i, (words, state) in enumerate((("静态规则挂进合入门禁", "done"), ("七档视口的手机矩阵量出红灯", "open"),
                                                          ("改造前全站截图存好", "blocked")), 1)],
        "actions": [{"id": "a1", "title": "补齐压力夹具", "note": "长名字、长跨度、宽表格", "items": ["c2"], "topics": members[:2],
                     "state": "open", "at": now - day}]}))

    # 2. 一个回答：30 列的表、原样的 Markdown 链接、回答底栏凑齐（用时、用量、配置都有，出「详情」）
    head = "| " + " | ".join(f"第{i}列" for i in range(1, 31)) + " |"
    table = "\n".join([head, "|" + "---|" * 30, *("| " + " | ".join(f"{r}.{c}" for c in range(1, 31)) + " |" for r in range(1, 4))])
    links = "部署按 [部署文档](https://example.com/docs/deploy) 走，出事按 [回滚手册](https://example.com/docs/rollback) 回退。"
    topic(STRESS_ANSWER, 71, "回滚手册和三十列的对照表", updated=now - 900, begun=now - 4 * hour,
          latest=links)
    turn(STRESS_ANSWER, 1, "owner", "把三十个指标排成一张表，顺便写清楚出事怎么回滚", now - 4 * hour, None)
    turn(STRESS_ANSWER, 2, "agent", f"**结论**：表在下面，{links}\n\n{table}\n\n- 每列一个指标\n- 原始链接：https://example.com/docs/rollback",
         now - 4 * hour + 60, 1260, usage={"input": 860_000, "output": 24_000, "cache_read": 731_000, "total": 884_000},
         ran_with=ran, speed=79)

    # 3. 在跑 200 步、步骤是很长的命令
    command = ("python3 -B scripts/web_shots.py --build /absolute/covey-web --out /absolute/check --stability "
               "--browser /absolute/headless_shell")
    steps = [{"id": f"st-{i}", "kind": "command", "label": f"{command} # 第 {i} 步", "started_at": now - 1800 + i * 8,
              **({} if i == STRESS_STEPS else {"ended_at": now - 1800 + i * 8 + 5}), "status": "running" if i == STRESS_STEPS else "done"}
             for i in range(1, STRESS_STEPS + 1)]
    topic(STRESS_LONG, 72, "跑两百步的长命令", tone="running", state="在做", updated=now - 5, begun=now - 1800,
          progress={"phase": "跑全量回归", "plan_done": STRESS_STEPS - 1, "plan_total": STRESS_STEPS})
    turn(STRESS_LONG, 1, "owner", "把手机矩阵跑两百遍，看探针稳不稳", now - 1800, None)
    turn(STRESS_LONG, 2, "agent", "正在跑第 200 遍。", now - 1790, None, status="running", steps=steps, total_steps=STRESS_STEPS)

    # 4. 看板「在做」长短混在一起：折两行的长标题、这一步写得很长、跑了一个多小时的，和只有两三个字的。
    #    手机上这一栏曾整块居中、长的第二行顶出屏幕，演示数据里只有一条短标题时看不出来
    for n, (title, phase, ran_for, plan) in enumerate(STRESS_RUNNING, 1):
        key = f"ab{n:030x}"
        progress = {"phase": phase, "plan_done": plan[0], "plan_total": plan[1]} if phase else {}
        if phase and n == 1:
            progress["command"] = {"since": now - 600, "seconds": 600}
        topic(key, 72 + n, title, tone="running", state="在做", updated=now - 20 * n, begun=now - ran_for, progress=progress)
        turn(key, 1, "owner", title, now - ran_for, None)
        turn(key, 2, "agent", "在做。", now - ran_for + 5, None, status="running",
             steps=[{"id": "st-1", "kind": "command", "label": phase or title, "started_at": now - 60, "status": "running"}])

    # 5. 换配置要的模型目录：话题页输入栏的「换配置」才画成能点的按钮
    launch = {"models": [{"key": f"claude:{model}", "harness": "claude", "harness_title": TITLES["claude"], "provider": "",
                          "provider_title": "自带", "label": label, "budgets": [{"value": v, "text": v} for v in ("high", "xhigh")],
                          "default_budget": "high", "start_budget": "xhigh", "bridge_tools": True, "compaction": True,
                          "work_modes": ["auto"], "work_mode_texts": {"auto": "自动（按任务挑）"}}
                         for model, label in (("claude-opus-5-5", "Opus 5.5"), ("claude-sonnet-5-5", "Sonnet 5.5"))],
              "supports_project": True, "preselect": {key: STRESS_CONFIG[key] for key in ("model", "effort", "work_mode")}}
    return items, launch


def demo_extra(state, now, scratch, names, extra=()):
    """The demo data the pages ``names`` read beyond demo_state's, added to ``extra`` (the items made before it): records
    written into ``state``, items to push next to them. Called again with more names (the phone matrix's MATRIX_DATA) it adds
    only theirs, into the 设置 item made the first time."""
    from covey.core import web_sync
    extra = list(extra)
    if not any(each["type"] == "settings" and each["key"] == web_sync.SETTINGS_KEY for each in extra) and any(name in EXTRA for name in names):
        extra += [each for each in demo_assist(state, now) if "tidy" in names or not (each["type"] == "settings" and each["key"] == web_sync.TIDY_KEY)]
    if "pins" in names or "pinlist" in names:
        demo_pins(state, now)
    if any(name.startswith("group") for name in names):
        demo_groups(state, now)
    if "rail" in names:
        demo_rail(state, now)
    if "drafts" in names:
        demo_drafts(state, now)
    if any(name.startswith("usage") for name in names):
        demo_usage(state, now)
    if "memory" in names:
        demo_memory(state, now)
    if "quota" in names or "rail" in names:
        extra += demo_quota(state, now)
    if "schedules" in names or "schedule_form" in names:
        extra += demo_schedules(state, now)
    if "devices" in names:  # 工作空间 (路径与设备): its parts go into the 设置 item demo_assist made.
        parts = demo_devices(state, now, scratch)
        extra = [web_sync.item("settings", web_sync.SETTINGS_KEY,
                               {**each["data"], **parts, "tabs": [*each["data"]["tabs"], {"key": "repos", "label": "常用路径"},
                                                                  {"key": "nodes", "label": "设备"}]})
                 if each["type"] == "settings" and each["key"] == web_sync.SETTINGS_KEY else each for each in extra]
    if "rules" in names or "turns" in names:  # 角色规则 (v57): the home block and the home_files item with its roles.
        block, files = demo_rules(state, now, scratch)
        extra = [web_sync.item("settings", web_sync.SETTINGS_KEY, {**each["data"], "home": block})
                 if each["type"] == "settings" and each["key"] == web_sync.SETTINGS_KEY else each for each in extra]
        extra.append(web_sync.item("settings", web_sync.HOME_FILES_KEY, files))
    return extra


def push(state, base, key_file, now, extra=()):
    """Push the demo with Covey's own sync (two passes: what the first look learned, the lead's project, goes too), and
    本周用量 as app/web/web_settings.py counts it (the Bridge pushes it with its settings, which this demo has none of)."""
    from covey.app.panels import weekly_usage
    from covey.app.web.web_sync import WebSync
    from covey.core import http_upstream, web_sync
    from covey.core.jobs import select_job_records
    from covey.core.state import write_json
    config = state / "web.json"
    write_json(config, {"base_url": base + "/openapi", "key_file": str(key_file)})
    os.environ[web_sync.CONFIG_ENV] = str(config)
    runtime = SimpleNamespace(log=lambda *words, **_: None, shutdown=threading.Event(), owner_open_id="ou_demo_owner",
                              # 群里的话题 (v61): the demo's group, when demo_groups wrote it; the demo's owner for who started what.
                              access=SimpleNamespace(owner_chat=lambda: CHAT, owner_space=lambda: CHAT,
                                                     is_owner=lambda user: user == "ou_demo_owner",
                                                     web_groups=lambda: {GROUP: "team"} if (state / "spaces").is_dir() else {}),
                              jobs=SimpleNamespace(topic_jobs=lambda topic, chat: []))
    harnesses = {name: SimpleNamespace(spec=SimpleNamespace(title=title)) for name, title in TITLES.items()}
    env = SimpleNamespace(state_dir=state, runtime=runtime, topics=SimpleNamespace(target=lambda *_: None, harnesses=harnesses))
    sync = WebSync(runtime, env)
    sync.client.opener = http_upstream.opener(direct=True)
    pushed = sync.push_once(now)
    time.sleep(1.5)
    pushed += sync.push_once(time.time())
    since = now - weekly_usage.WINDOW_DAYS * 86400
    found = weekly_usage.summarize(select_job_records(state, lambda r: (weekly_usage.created_at(r) or 0) >= since), now, TITLES)
    usage = {**found, "outcomes": dict(found["outcomes"]), "ended": dict(found["ended"]), "at": now,
             "history": weekly_usage.history(state, now, TITLES)}
    detail = weekly_usage.history(state, now, TITLES, detail=True)  # 用量明细 (v51), as app/web/web_settings.py usage_detail has it.
    detail = {"at": now, **{key: detail[key] for key in ("days", "first", "topics", "models", "projects")}}
    all_extra = [web_sync.item("settings", web_sync.USAGE_KEY, usage),
                 web_sync.item("settings", web_sync.USAGE_DETAIL_KEY, detail), *extra]
    chunk = 150
    for off in range(0, len(all_extra), chunk):
        sync.client.request("POST", "/sync/upsert", {"items": all_extra[off:off + chunk], "deleted": []})
    return pushed + len(all_extra)


def call(base, path, *, method="GET", body=None, headers=None):
    request = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"user-agent": UA, **({"content-type": "application/json"} if body is not None else {}),
                                              **(headers or {})})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30)


def cookie_of(response, name):
    return next(value.split(";")[0] for key, value in response.headers.items()
                if key.lower() == "set-cookie" and value.startswith(name + "="))


def login(base, key):
    """The page's session cookie (name, value): a login request, then the owner's approval pushed as Covey pushes it."""
    response = call(base, "/api/auth/login-requests", method="POST", headers={"x-covey-csrf": "1"})
    request = json.loads(response.read())
    waiting = cookie_of(response, "covey_login")
    call(base, "/openapi/sync/upsert", method="POST", headers={"authorization": f"Bearer {key}"},
         body={"items": [{"type": "login", "key": request["id"], "rev": "d-approved",
                          "data": {"decision": "approved", "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}}]})
    name, _, value = cookie_of(call(base, f"/api/auth/login-requests/{request['id']}", headers={"cookie": waiting}),
                               "covey_session").partition("=")
    return name, value


def shoot(base, cookie, out, browser, pages, variants=False):
    """Each page at each size and theme; the T884 pages (EXTRA) as their FOCUS shows them, and with ``variants`` their
    samples (VARIANTS) too."""
    from playwright.sync_api import sync_playwright
    paths = {**PAGES, **EXTRA}
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))
        for size, options in SIZES.items():
            for theme in ("dark", "light"):
                context = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **options)
                context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
                context.add_init_script(f"try {{ localStorage.setItem('covey.theme', '{theme}'); localStorage.setItem('covey.lastWorkPath.v1', '/'); }} catch (e) {{}}")
                page = context.new_page()
                for name in pages:
                    looks = [("A", None)] + ([(v, v) for v, sizes in VARIANTS.get(name, {}).items() if size in sizes]
                                             if variants else [])
                    for look, sample in looks:
                        page.goto(base + paths[name], wait_until="networkidle")
                        page.wait_for_timeout(1500)
                        if name in PREPARE:
                            page.evaluate(PREPARE[name])
                            page.wait_for_timeout(300)
                        if sample:
                            key = f"{name}-{sample}"
                            if key in SAMPLE_CSS:
                                page.add_style_tag(content=SAMPLE_CSS[key])
                            if key in SAMPLE_JS:
                                page.evaluate(SAMPLE_JS[key])
                            page.wait_for_timeout(300)
                        tag = f"-{look}" if name in EXTRA else ""
                        path = out / f"web-{name}{tag}-{size}-{theme}.png"
                        focus = page.locator(FOCUS[name]).first if name in FOCUS else None
                        if focus is not None and focus.count() and focus.is_visible():
                            focus.scroll_into_view_if_needed()
                        page.screenshot(path=str(path))
                        print(path)
                context.close()
        chromium.close()


# 网页稳定性检查（--stability）：每页首屏允许的布局位移。超过 0.1 人就看得出“跳了一下”（web.dev 的 CLS 好坏线）
MAX_SHIFT = 0.1
# 对话不满一屏时，第一块离对话区上沿最多这么远（px；对话区自己的上边距 16px，T1070：以前贴底排，上面空一大块）
MAX_FEED_GAP = 48
STABLE_PAGES = {**PAGES, "running": "/topics/" + "8" * 32, "lead": f"/projects/{PID}/chat", "brief": f"/projects/{PID}/brief",
                # Every other route (U27): 话题 as a page, 设置 (a list on a phone) and its pages, 专项一览, 搜索, 新话题, 周期任务
                "topics": "/topics", "settings": "/settings", "config": "/settings/config", "usage": "/settings/usage?r=7",
                "projects": "/projects", "search": "/search", "new": "/new", "schedules": "/schedules"}
SCALE_PAGES = {
    "board": "/", "hall": "/butler", "project": f"/projects/{PID}", "topic": "/topics/" + "7" * 32,
    "running": f"/topics/{SCALE_RUNNING_ID}", "topics": "/topics", "projects": "/projects",
    "settings": "/settings", "config": "/settings/config", "quota": "/settings/quota", "memory": "/settings/memory",
}
SCALE_DATA = ("assist", "schedules", "usage", "drafts", "quota", "memory")
# 客户端切页路线（SPA 导航不刷新整页）：依次点击站内链接检查切页位移与 0 报错
SCALE_SWITCHES = {
    "desktop": (
        ("switch_hall", 'a[href="/butler"]', "/butler"),
        ("switch_running", f'a[href="/topics/{SCALE_RUNNING_ID}"]', f"/topics/{SCALE_RUNNING_ID}"),
        ("switch_projects", 'a[href="/projects"]', "/projects"),
        ("switch_settings", 'a[href="/settings"]', "/settings"),
        ("switch_quota", '[data-testid="settings-nav-quota"]', "/settings/quota"),
        ("switch_back_work", '[data-testid="settings-back"]', "/"),
    ),
    "narrow": (
        ("switch_hall", 'a[href="/butler"]', "/butler"),
        ("switch_running", f'a[href="/topics/{SCALE_RUNNING_ID}"]', f"/topics/{SCALE_RUNNING_ID}"),
        ("switch_projects", 'a[href="/projects"]', "/projects"),
        ("switch_settings", 'a[href="/settings"]', "/settings"),
        ("switch_quota", '[data-testid="settings-nav-quota"]', "/settings/quota"),
    ),
    "phone": (
        ("switch_hall", '[data-testid="switcher-butler-row"] a', "/butler"),
        ("switch_topics", 'a[href="/topics"]', "/topics"),
        ("switch_projects", 'a[href="/projects"]', "/projects"),
        ("switch_settings", '[data-testid="switcher-nav-settings"]', "/settings"),
        ("switch_board", '[data-testid="switcher-nav-board"]', "/"),
    ),
}
# The demo data those pages read, pushed as for --pages (设置's item, 周期任务, 用量), and 代发 drafts long enough to need
# more than a phone's width (T1093: the 看板's row of them once made the whole page draggable sideways).
STABLE_DATA = ("assist", "schedules", "usage", "drafts")
# A phone's first-level pages: its navigation is only the tab bar at the bottom (U27), so each of them shows it.
PHONE_FIRST = ("board", "hall", "projects", "topics", "settings")
# 页面一载入就记布局位移（PerformanceObserver 的 layout-shift，最近有过输入的不算）
SHIFTS = """(() => { window.__shifts = []; try { new PerformanceObserver((list) => { for (const e of list.getEntries())
    if (!e.hadRecentInput) window.__shifts.push({ v: e.value, n: (e.sources || []).map((s) => s.node && s.node.className
    ? String(s.node.className).slice(0, 40) : '').slice(0, 3) }); }).observe({ type: 'layout-shift', buffered: true }); } catch (e) {} })();"""
# 各页自己竖着滚的那个滚动区（html、body 不滚，T1093）：横向越界时手指能把整页左右拖，露出右边一大块空白
PAGE_SCROLLERS = ".cv :is(.nb-scroll, .tl-page, .pl-page, .feed, .st-wrap, .st-main, .st-gnav, .lx-page, .scroll, .a-prmob, .bo-page, .pm-scroll)"
# 设置页的控件（T1237：扩展一节的几行套在量成 0 宽的盒子里，控件全被裁掉，那一节只剩大片空白）：画出来了的每个控件都要有宽度，
# 也不被外面 overflow 是 hidden、clip 的盒子横着裁掉（auto、scroll 的能滚过去看，不算）
SETTINGS_CONTROLS = ".cv :is(.st-wrap, .st-shell) :is(input, select, textarea, button)"
LOOK = """() => { const PAGE_SCROLLERS = '""" + PAGE_SCROLLERS + """'; const de = document.documentElement;
    const h1 = [...document.querySelectorAll('.cv .main .hd h1')].find((e) => !e.closest('.kp-off')) || null;
    const hd = h1 ? h1.closest('.hd') : null;
    const hdPill = hd ? hd.querySelector('.l1 .pill') : null;
    const hdGoal = hd ? hd.querySelector('.goal') : null;
    const rectsHit = (a, b) => {
      if (!a || !b || !a.checkVisibility() || !b.checkVisibility()) return false;
      const r1 = a.getBoundingClientRect(), r2 = b.getBoundingClientRect();
      return Math.min(r1.right, r2.right) - Math.max(r1.left, r2.left) > 1
        && Math.min(r1.bottom, r2.bottom) - Math.max(r1.top, r2.top) > 1;
    };
    const cut = (e) => { const r = e.getBoundingClientRect(); if (r.width < 1) return true;
      for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { const o = getComputedStyle(p).overflowX;
        if (o !== 'hidden' && o !== 'clip') continue; const q = p.getBoundingClientRect();
        if (Math.min(r.right, q.right) - Math.max(r.left, q.left) < r.width - 1) return true; } return false; };
    const box = document.querySelector('.cv .mcomp .ProseMirror, .cv .mcomp textarea, .cv .composer .ProseMirror, .cv .composer textarea');
    const feed = document.querySelector('.cv .feed'); const col = feed && feed.querySelector(':scope > .col');
    return { feed_gap: feed && col && feed.scrollHeight <= feed.clientHeight + 1
               ? Math.round(col.getBoundingClientRect().top - feed.getBoundingClientRect().top) : null,
             shift: (window.__shifts || []).reduce((a, e) => a + e.v, 0), sources: (window.__shifts || []).slice(0, 3),
             scrolls: de.scrollHeight > de.clientHeight + 1, wide: [...document.querySelectorAll(PAGE_SCROLLERS)]
               .filter((e) => !e.closest('.kp-off') && e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)
               .map((e) => '.' + String(e.className).trim().split(/\\s+/).join('.') + ' ' + e.scrollWidth + '/' + e.clientWidth),
             overflows: de.scrollWidth > de.clientWidth + 1,
             cut: [...document.querySelectorAll('""" + SETTINGS_CONTROLS + """')].filter((e) => e.getClientRects().length && cut(e))
               .map((e) => e.tagName.toLowerCase() + (e.getAttribute('aria-label') ? '「' + e.getAttribute('aria-label') + '」' : '')
                 + ' ' + Math.round(e.getBoundingClientRect().width) + 'px').slice(0, 8),
             title_y: h1 ? Math.round(h1.getBoundingClientRect().top) : null,
              title_w: h1 ? Math.round(h1.getBoundingClientRect().width) : null,
              title_cut: !!(h1 && h1.scrollWidth > h1.clientWidth + 1 && h1.getBoundingClientRect().width < 120),
              hd_overlap: rectsHit(hdPill, hdGoal) ? 'pill×goal' : '',
              tabs: !!document.querySelector('.cv .nb-tabs a'),
             switcher: !!document.querySelector('[data-testid="phone-switch-inline"], [data-testid="phone-switch-float"], [data-testid="mtop-switcher-btn"]'),
             input_px: box ? parseFloat(getComputedStyle(box).fontSize) : null,
             viewport: (document.querySelector('meta[name=viewport]') || {}).content || '',
             touch_action: getComputedStyle(de).touchAction }; }"""


def stability_problems(looks):
    """What of the measurements (``looks``: size -> page -> LOOK) breaks the rules; empty when the page holds still."""
    bad = []
    for size, pages in looks.items():
        for name, look in pages.items():
            if look["shift"] > MAX_SHIFT:
                bad.append(f"{size} {name}: 首屏位移 {look['shift']:.3f}，超过 {MAX_SHIFT}（{look['sources']}）")
            if look["scrolls"] or look["overflows"]:
                bad.append(f"{size} {name}: 整页{'能上下滚' if look['scrolls'] else ''}{'横向溢出' if look['overflows'] else ''}")
            if look.get("wide"):
                bad.append(f"{size} {name}: 页的滚动区横向溢出（{'；'.join(look['wide'])}）")
            if look.get("cut"):
                bad.append(f"{size} {name}: 设置里的控件被裁掉或没有宽度（{'；'.join(look['cut'])}）")
            if "user-scalable=no" not in look["viewport"].replace(" ", ""):
                bad.append(f"{size} {name}: viewport 没禁缩放（{look['viewport']}）")
            if (look.get("feed_gap") or 0) > MAX_FEED_GAP:
                bad.append(f"{size} {name}: 对话不满一屏却没从顶上排，上面空了 {look['feed_gap']}px")
            if look.get("console_errors"):
                bad.append(f"{size} {name}: 控制台有 {len(look['console_errors'])} 条报错（{'；'.join(look['console_errors'][:3])}）")
        if size in ("desktop", "narrow"):
            ys = {name: look["title_y"] for name, look in pages.items()
                  if not name.startswith("switch_") and look["title_y"] is not None}
            if ys and max(ys.values()) - min(ys.values()) > 1:
                bad.append(f"{size}: 各页标题高度不一样 {ys}")
            for name, look in pages.items():
                if look.get("title_cut"):
                    bad.append(f"{size} {name}: 页头标题被挤成 {look.get('title_w')}px（小于 120px）")
                if look.get("hd_overlap"):
                    bad.append(f"{size} {name}: 页头状态胶囊与副文重叠（{look['hd_overlap']}）")
        if size == "phone":
            for name, look in pages.items():
                if look["tabs"]:
                    bad.append(f"phone {name}: 方向 B 已取消常驻底部标签栏，但页面仍渲染 .nb-tabs")
            for name in ("topic", "running"):
                look = pages.get(name)
                if look and (look["input_px"] or 0) < 16:
                    bad.append(f"phone {name}: 输入框 {look['input_px']}px，小于 16px（iOS 聚焦会放大整页）")
            for name in PHONE_FIRST:
                if pages.get(name) and pages[name].get("switcher") is False:
                    bad.append(f"phone {name}: 一级页缺少方向 B 切换入口")
            if any(look["touch_action"] != "pan-x pan-y" for look in pages.values()):
                bad.append(f"phone: html 的 touch-action 不是 pan-x pan-y（{[look['touch_action'] for look in pages.values()]}）")
    return bad


def stability(base, cookie, out, browser, *, scale=False):
    """Measure every page of STABLE_PAGES (or SCALE_PAGES + SPA route switches on 1440/1024/390 when ``scale`` is true),
    write stability.json, and return any rule violations."""
    from playwright.sync_api import sync_playwright
    looks = {}
    sizes = SCALE_SIZES if scale else SIZES
    pages = SCALE_PAGES if scale else STABLE_PAGES
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))
        for size, options in sizes.items():
            context = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **options)
            context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
            context.add_init_script("try { localStorage.setItem('covey.theme', 'dark'); localStorage.setItem('covey.lastWorkPath.v1', '/'); } catch (e) {}")
            context.add_init_script(SHIFTS)
            page = context.new_page()
            console_errors = []
            def _clip(text):
                return text[:200] + "…" if len(text) > 200 else text
            page.on("console", lambda msg: console_errors.append(_clip(msg.text)) if msg.type == "error" else None)
            page.on("pageerror", lambda err: console_errors.append(_clip(str(err))))
            looks[size] = {}
            for name, path in pages.items():
                console_errors.clear()
                page.goto(base + path, wait_until="load")
                page.wait_for_timeout(4000)
                measured = page.evaluate(LOOK)
                if console_errors:
                    measured["console_errors"] = list(console_errors)
                looks[size][name] = measured
            if scale and size in SCALE_SWITCHES:
                page.goto(base + "/", wait_until="load")
                page.wait_for_timeout(3000)
                for step_name, selector, fallback_path in SCALE_SWITCHES[size]:
                    console_errors.clear()
                    page.evaluate("() => { window.__shifts = []; }")
                    loc = page.locator(selector).first
                    if loc.count() and loc.is_visible():
                        loc.click()
                    else:
                        page.evaluate("(p) => { window.history.pushState({}, '', p); window.dispatchEvent(new PopStateEvent('popstate')); }", fallback_path)
                    page.wait_for_timeout(2500)
                    measured = page.evaluate(LOOK)
                    if console_errors:
                        measured["console_errors"] = list(console_errors)
                    looks[size][step_name] = measured
            context.close()
        chromium.close()
    bad = stability_problems(looks)
    (out / "stability.json").write_text(json.dumps({"scale": scale, "counts": SCALE_COUNTS if scale else None,
                                                    "looks": looks, "problems": bad}, ensure_ascii=False, indent=1), encoding="utf-8")
    return bad


# 手机矩阵（--stability 第二段，docs/testing.md 手机矩阵）：7 档视口 × 深浅色 × 全路由，每页跑一遍 PROBE、存一张截图（--out 的
# album/），再跑冷启动和深链两段流程。量到的红灯按「探针 → 页@视口 → 处数」（深浅色取多的）和 tests/golden/phone-probes.json 比：
# 多了算新毛病、退出码 1；少了提示用 --write-known 把基线收紧
TOUCH = dict(is_mobile=True, has_touch=True)
MATRIX_SIZES = {
    "375x667": dict(viewport={"width": 375, "height": 667}, device_scale_factor=2, **TOUCH),  # iPhone SE：最窄
    "390x844": dict(viewport={"width": 390, "height": 844}, device_scale_factor=3, **TOUCH),  # iPhone 14/15/16
    "402x874": dict(viewport={"width": 402, "height": 874}, device_scale_factor=3, **TOUCH),  # iPhone 18 Pro：主基准
    "402x768": dict(viewport={"width": 402, "height": 768}, device_scale_factor=3, **TOUCH),  # 同一台手机的飞书内置浏览器
    "402x432": dict(viewport={"width": 402, "height": 432}, device_scale_factor=3, **TOUCH),  # 飞书里弹出中文键盘
    "430x932": dict(viewport={"width": 430, "height": 932}, device_scale_factor=3, **TOUCH),  # Pro Max
    "820x1180": dict(viewport={"width": 820, "height": 1180}, device_scale_factor=2),  # 窄电脑外壳：鼠标，不量 44px 热区
}
# 键盘态：对话页先按 402×768 打开、聚焦输入框打一段字，再缩到 432 高，走页面自己的 visualViewport 逻辑（pageMotion.ts）
KEYBOARD = "402x432"
KEYBOARD_FROM = 768
TYPED = "键盘弹起来以后，对话还剩多高能看：这一段字长到折成三四行，输入框跟着长高，看看对话区被挤成多少。"
# 每档的安全区（上，下）px：状态栏和灵动岛、Home 条；飞书内置浏览器顶上是飞书自己的导航栏，不算页面的
SAFE_AREAS = {"375x667": (20, 0), "390x844": (47, 34), "402x874": (62, 34), "402x768": (0, 34), "402x432": (0, 0),
              "430x932": (59, 34), "820x1180": (0, 0)}
CORNER = (120, 56)  # 右下角平台浮标会盖住的地方：主确认键、发送键不放这里（宽, 高）
MIN_HIT = 44
MIN_READ = 240
MATRIX_SETTLE = 600  # 页面放开动画（外壳去掉 cv-boot）、同步提示条收起以后，再等这么久量（ms）
# 页面拿到线上快照了：外壳去掉 cv-boot（首份快照落地后 600ms），“正在同步最新状态”的提示条和专项页的同步占位都收起
SETTLED = "() => !!document.querySelector('.cv') && !document.querySelector('.cv.cv-boot, [data-testid=boot-sync-bar], .cv .sync-wait')"
# 量之前把会结束的动画直接放完（一直转的转圈不动）：开着安全区模拟（CDP 的 Emulation.setSafeAreaInsetsOverride）时，无头 Chromium
# 偶尔不推进动画，刚挂上的淡入（工作空间页的 .ws）卡在第一帧、整块透明度 0，截图发暗、探针当它看不见；改前的构建强制打开模拟也一样
FINISH = """() => { for (const a of document.getAnimations()) { const t = a.effect && a.effect.getComputedTiming();
  if (t && Number.isFinite(t.endTime) && a.playState !== 'finished') a.finish(); } }"""
# 对话页另要对话区出来、「载入对话…」收起
TALK_SETTLED = "() => !!document.querySelector('.cv .feed') && !document.querySelector('.cv .feed.wait, .cv .feed-wait')"
# 各个竖着滚的区域停住了：对话载入后会自己滚到最新，量的时候不能还在滚
SCROLLS = "() => [...document.querySelectorAll('" + PAGE_SCROLLERS + "')].map((e) => e.scrollTop).join(',')"
COMPOSER = ".cv .mcomp textarea, .cv .mcomp .ProseMirror, .cv .composer textarea, .cv .composer .ProseMirror"
MATRIX_PAGES = {
    "board": "/", "hall": "/butler", "projects": "/projects", "topics": "/topics", "search": "/search?q=回滚手册", "new": "/new",
    "schedules": "/schedules", "memory": "/memory",
    "project": f"/projects/{PID}", "brief": f"/projects/{PID}/brief", "rail": f"/projects/{PID}/rail", "pmemory": f"/projects/{PID}/memory",
    "project2": f"/projects/{STRESS_PID}", "brief2": f"/projects/{STRESS_PID}/brief",
    "topic": "/topics/" + "7" * 32, "idle": "/topics/" + "6" * 32, "running": "/topics/" + "8" * 32, "stopped": "/topics/" + "5" * 32,
    "answer": f"/topics/{STRESS_ANSWER}", "longcmd": f"/topics/{STRESS_LONG}", "cfg_pop": f"/topics/{STRESS_ANSWER}",
    "settings": "/settings", "general": "/settings/general", "config": "/settings/config", "proxy": "/settings/proxy",
    "workspace": "/settings/workspace", "devices": "/settings/workspace?at=devices", "rules": "/settings/workspace?at=rules",
    "smemory": "/settings/memory", "usage": "/settings/usage?r=7", "usage_cal": "/settings/usage?r=7", "quota": "/settings/quota",
    "upgrade": "/settings/upgrade", "about": "/settings/about",
}
# 打开着的弹窗：用量的日历、话题页的换配置
MATRIX_OPEN = {"usage_cal": PREPARE["usage_cal"], "cfg_pop": "() => document.querySelector('[data-testid=config-bar]')?.click()"}
CONVERSATIONS = ("hall", "project", "project2", "topic", "idle", "running", "stopped", "answer", "longcmd")
# 矩阵另要的演示数据（推在第一段量完之后，第一段的页面照旧）：额度（两个窗口差得很远的账号）、记忆、看板右栏、设备、角色规则
MATRIX_DATA = ("quota", "memory", "rail", "devices", "rules")
FIRST_LEVEL = ("/", "/butler", "/projects", "/topics", "/settings")
COLD = "402x768"  # 冷启动在飞书这档量（对话接口压慢 3 秒，看 800ms 时有没有东西）
LINK = "402x874"  # 深链返回和跨专项切换
PROBES = {
    "overflow": "越界：整页横向溢出、没标 data-hscroll 的横滑、伸出屏幕",
    "clipped": "硬裁：内容比盒子宽，被裁掉又没有省略号",
    "overlap": "重叠：字、图标互相压住，或图标画得比给的尺寸大",
    "hit-size": "热区小于 44px（按真打点量）",
    "hit-overlap": "相邻控件的热区叠在一起",
    "safe-area": "安全区：没开 viewport-fit=cover，或控件压在状态栏、Home 条下面",
    "keyboard": "键盘弹起后对话区不到 240px",
    "corner": "主确认键、发送键在右下角浮标区（120×56）",
    "align": "列表行的内容被意外居中，或伸过行的右内边距",
    "cold-start": "专项冷启动首帧空着、负责人的轮次不出来",
    "deep-link": "从链接打开后两步返回不到一级页、换专项超过两步",
}
# 每页载入前：主题、12 个最近打开（工作标签）、安全区变量（tokens.css 的 --sa-*，以后的页面读它们）
MATRIX_INIT = """((o) => { try { localStorage.setItem('covey.theme', o.theme); localStorage.setItem('covey.workTabs.v1', JSON.stringify(o.tabs)); localStorage.setItem('covey.lastWorkPath.v1', '/'); } catch (e) {}
  document.addEventListener('DOMContentLoaded', () => { const s = document.createElement('style');
    s.textContent = ':root,.cv{--sa-t:' + o.safe[0] + 'px!important;--sa-b:' + o.safe[1] + 'px!important;--sa-l:0px!important;--sa-r:0px!important}';
    document.head.appendChild(s); }); })(%s);"""
PROBE = """(o) => {
  const vw = window.innerWidth, vh = window.innerHeight, de = document.documentElement, VIEW = { l: 0, t: 0, r: vw, b: vh };
  const memo = new Map(); const cs = (e) => { let s = memo.get(e); if (!s) { s = getComputedStyle(e); memo.set(e, s); } return s; };
  const shown = (e) => e.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const R = (r) => ({ l: r.left, t: r.top, r: r.right, b: r.bottom });
  const cap = (a, b) => ({ l: Math.max(a.l, b.l), t: Math.max(a.t, b.t), r: Math.min(a.r, b.r), b: Math.min(a.b, b.b) });
  const area = (a) => Math.max(0, a.r - a.l) * Math.max(0, a.b - a.t);
  const name = (e) => { if (!e) return '?'; const cls = [...e.classList].slice(0, 2).map((c) => '.' + c).join('');
    const words = (e.getAttribute('aria-label') || e.getAttribute('title') || e.textContent || '').trim().replace(/\\s+/g, ' ');
    return e.tagName.toLowerCase() + cls + (words ? '「' + words.slice(0, 12) + (words.length > 12 ? '…' : '') + '」' : ''); };
  const clips = new Map();
  const clipOf = (e) => { if (clips.has(e)) return clips.get(e); const c = { ...VIEW };
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { const s = cs(p);
      if (s.overflowX !== 'visible' || s.overflowY !== 'visible') { const q = R(p.getBoundingClientRect());
        if (s.overflowX !== 'visible') { c.l = Math.max(c.l, q.l); c.r = Math.min(c.r, q.r); }
        if (s.overflowY !== 'visible') { c.t = Math.max(c.t, q.t); c.b = Math.min(c.b, q.b); } }
      if (s.position === 'fixed') break; }
    clips.set(e, c); return c; };
  const xClipped = (e) => { for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { if (cs(p).overflowX !== 'visible') return true; if (cs(p).position === 'fixed') return false; } return false; };
  const out = { overflow: [], clipped: [], overlap: [], 'hit-size': [], 'hit-overlap': [], 'safe-area': [], keyboard: [], corner: [], align: [] };
  const add = (k, what) => out[k].push(what);
  const all = [...document.querySelectorAll('body *')].filter((e) => !e.closest('.kp-off'));

  // ① 越界
  if (de.scrollWidth > de.clientWidth + 1) add('overflow', '整页横向溢出 ' + de.scrollWidth + '/' + de.clientWidth);
  const spilled = [];
  for (const e of all) { const s = cs(e);
    if ((s.overflowX === 'auto' || s.overflowX === 'scroll') && e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1 && !e.closest('[data-hscroll]') && shown(e))
      add('overflow', name(e) + ' 横着能滚 ' + e.scrollWidth + '/' + e.clientWidth + '，没标 data-hscroll');
    const r = e.getBoundingClientRect();
    if (r.width < 1 || r.right <= 0 || r.left >= vw || (r.right <= vw + 1 && r.left >= -1)) continue;
    if (spilled.some((x) => x.contains(e)) || xClipped(e) || !shown(e)) continue;
    spilled.push(e); add('overflow', name(e) + ' 伸出屏幕 ' + Math.round(Math.max(r.right - vw, -r.left)) + 'px'); }

  // ② 硬裁
  for (const e of all) { const s = cs(e);
    if ((s.overflowX !== 'hidden' && s.overflowX !== 'clip') || e.clientWidth < 1 || e.scrollWidth <= e.clientWidth + 1) continue;
    // flex、grid 盒子直接写的字是匿名项，它的 text-overflow 管不到：照样算硬裁（手机页头标题就是这样裁掉半个字的）
    if ((s.textOverflow === 'ellipsis' && !/flex|grid/.test(s.display)) || (s.webkitLineClamp && s.webkitLineClamp !== 'none') || e.closest('[data-hscroll]')) continue;
    if (!shown(e) || area(cap(R(e.getBoundingClientRect()), VIEW)) < 1) continue;
    add('clipped', name(e) + ' 内容比盒子宽 ' + (e.scrollWidth - e.clientWidth) + 'px，被裁掉、没有省略号'); }

  // ③ 重叠：字（每行的字形中间那段）、图标、图片两两比，叠出 2px² 以上算；同一层（都不在吸顶/固定层里，或在同一个里）才比
  const ids = new Map(); const id = (e) => { if (!ids.has(e)) ids.set(e, ids.size); return ids.get(e); };
  const layer = (e) => { for (let p = e; p && p !== document.body; p = p.parentElement) { const q = cs(p).position; if (q === 'fixed' || q === 'sticky') return p; } return null; };
  const leaves = [];
  const tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = tw.nextNode(); n; n = tw.nextNode()) { if (!n.nodeValue.trim()) continue; const p = n.parentElement;
    if (!p || p.closest('.kp-off, script, style, noscript, svg') || !shown(p)) continue;
    const range = document.createRange(); range.selectNodeContents(n); const ps = cs(p); let clip = clipOf(p);
    if (ps.overflowX !== 'visible' || ps.overflowY !== 'visible') { const q = R(p.getBoundingClientRect());
      clip = cap(clip, { l: ps.overflowX !== 'visible' ? q.l : -1e9, t: ps.overflowY !== 'visible' ? q.t : -1e9, r: ps.overflowX !== 'visible' ? q.r : 1e9, b: ps.overflowY !== 'visible' ? q.b : 1e9 }); }
    for (const r of range.getClientRects()) { const h = r.bottom - r.top;
      const c = cap({ l: r.left + 0.5, t: r.top + h * 0.2, r: r.right - 0.5, b: r.bottom - h * 0.2 }, clip);
      if (area(c) > 2) leaves.push({ e: p, c }); } }
  for (const e of document.querySelectorAll('svg, img')) {
    if (e.closest('.kp-off') || (e.parentElement && e.parentElement.closest('svg')) || !shown(e)) continue;
    const c = cap(R(e.getBoundingClientRect()), clipOf(e)); if (area(c) <= 2) continue; leaves.push({ e, c });
    const asked = parseFloat(e.getAttribute('width') || ''); const drawn = e.getBoundingClientRect().width;
    if (e.tagName.toLowerCase() === 'svg' && asked > 0 && drawn >= asked * 1.5) add('overlap', name(e.parentElement) + ' 里的图标给的 ' + asked + 'px，画成 ' + Math.round(drawn) + 'px'); }
  const grid = new Map(); const G = 48;
  leaves.forEach((x, i) => { for (let gx = Math.floor(x.c.l / G); gx <= Math.floor(x.c.r / G); gx++) for (let gy = Math.floor(x.c.t / G); gy <= Math.floor(x.c.b / G); gy++) {
    const k = gx + ',' + gy; if (!grid.has(k)) grid.set(k, []); grid.get(k).push(i); } });
  const pairs = new Set();
  for (const cell of grid.values()) for (let a = 0; a < cell.length; a++) for (let b = a + 1; b < cell.length; b++) {
    const x = leaves[cell[a]], y = leaves[cell[b]];
    if (x.e === y.e || x.e.contains(y.e) || y.e.contains(x.e) || layer(x.e) !== layer(y.e)) continue;
    const ov = cap(x.c, y.c); if (area(ov) <= 2) continue;
    const key = Math.min(id(x.e), id(y.e)) + '-' + Math.max(id(x.e), id(y.e)); if (pairs.has(key)) continue; pairs.add(key);
    add('overlap', name(x.e) + ' 和 ' + name(y.e) + ' 叠了 ' + Math.round(ov.r - ov.l) + '×' + Math.round(ov.b - ov.t)); }

  // ④⑤ 控件：真打点量热区宽高（沿中线逐 2px 用 elementFromPoint 看点中的是谁）；热区（边框盒并上 ::after 扩出去的框，扣掉祖先裁切）两两比
  const ACT = 'a[href], button, [role=button], [role=tab], [role=link], [role=menuitem], [role=option], [role=checkbox], [role=radio], [role=switch], input:not([type=hidden]), select, textarea, summary';
  const act = (e) => (e && e.closest ? e.closest(ACT) : null);
  const ctrls = [...document.querySelectorAll(ACT)].filter((e) => { if (e.closest('.kp-off') || e.disabled || !shown(e) || cs(e).pointerEvents === 'none') return false;
    const r = e.getBoundingClientRect(); const x = (r.left + r.right) / 2, y = (r.top + r.bottom) / 2; return r.width > 0 && r.height > 0 && x >= 0 && x < vw && y >= 0 && y < vh; });
  const inText = (e) => cs(e).display === 'inline' && !!e.parentElement && !!e.parentElement.closest('p, li, td, th, blockquote');
  const coarse = matchMedia('(pointer: coarse)').matches;  // 44px 只对手指；鼠标（窄电脑外壳）不量
  // 只量整个露在外面的：一部分滚出了滚动区、或上下沿被底栏、吸顶页头这类别的固定层盖住的，量出来的是露出来那截，不是它自己的大小
  const whole = (e, r) => { const c = clipOf(e); if (r.left < c.l - 1 || r.top < c.t - 1 || r.right > c.r + 1 || r.bottom > c.b + 1) return false;
    const lay = layer(e), cx = (r.left + r.right) / 2;
    return [r.top + 1, r.bottom - 1].every((y) => { const hit = document.elementFromPoint(cx, y); return !hit || e.contains(hit) || hit.contains(e) || layer(hit) === lay; }); };
  for (const e of coarse ? ctrls : []) { if (inText(e)) continue;
    const r = e.getBoundingClientRect(); if (!whole(e, r)) continue; const cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2;
    let lo = Infinity, hi = -Infinity;
    for (let x = Math.max(0, r.left - 24); x <= Math.min(vw - 1, r.right + 24); x += 2) if (act(document.elementFromPoint(x, cy)) === e) { lo = Math.min(lo, x); hi = Math.max(hi, x); }
    const w = hi >= lo ? hi - lo + 2 : 0; lo = Infinity; hi = -Infinity;
    for (let y = Math.max(0, r.top - 24); y <= Math.min(vh - 1, r.bottom + 24); y += 2) if (act(document.elementFromPoint(cx, y)) === e) { lo = Math.min(lo, y); hi = Math.max(hi, y); }
    const h = hi >= lo ? hi - lo + 2 : 0;
    if (w && h && (w < o.minHit - 1 || h < o.minHit - 1)) add('hit-size', name(e) + ' ' + Math.round(w) + '×' + Math.round(h)); }
  const hitBox = (e) => { const r = R(e.getBoundingClientRect()); const a = getComputedStyle(e, '::after'); let box = r;
    if (a.content && a.content !== 'none' && a.position === 'absolute' && a.pointerEvents !== 'none') { const w = parseFloat(a.width), h = parseFloat(a.height);
      if (w > 0 && h > 0) { const cx = (r.l + r.r) / 2, cy = (r.t + r.b) / 2;
        box = { l: Math.min(r.l, cx - w / 2), t: Math.min(r.t, cy - h / 2), r: Math.max(r.r, cx + w / 2), b: Math.max(r.b, cy + h / 2) }; } }
    return cap(box, clipOf(e)); };
  // 只比点得到的：中心被遮罩这类不能点的东西盖住的（弹窗下面的页面）不算；被别的控件盖住的照算，那正是互撞。
  // 固定、吸顶层里的控件只和同一层的比：正文从底栏下面滚过去是设计如此
  const open = (e) => { const r = e.getBoundingClientRect(); const hit = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
    return !!hit && (e.contains(hit) || !!act(hit)); };
  const boxes = ctrls.filter((e) => !inText(e) && open(e)).map((e) => [e, hitBox(e)]);
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) { const [a, ra] = boxes[i], [b, rb] = boxes[j];
    if (a.contains(b) || b.contains(a) || layer(a) !== layer(b)) continue; const ov = cap(ra, rb); const w = ov.r - ov.l, h = ov.b - ov.t; if (w <= 4 || h <= 4) continue;
    const who = act(document.elementFromPoint((ov.l + ov.r) / 2, (ov.t + ov.b) / 2));
    add('hit-overlap', name(a) + ' × ' + name(b) + ' 叠 ' + Math.round(w) + '×' + Math.round(h) + '，点中间算' + (who === a ? '前一个' : who === b ? '后一个' : '别的')); }

  // ⑥ 安全区：只算真画在那一条里的（那一条里打点点中的是它自己）；被底部标签栏盖住、被滚动区裁掉的不在那里，不算
  const meta = (document.querySelector('meta[name=viewport]') || {}).content || '';
  const cover = /viewport-fit\\s*=\\s*cover/.test(meta);
  const exposed = (e, t, b) => { const c = cap(cap(R(e.getBoundingClientRect()), clipOf(e)), { l: 0, t, r: vw, b }); if (c.r - c.l < 1 || c.b - c.t < 1) return false;
    const x = (c.l + c.r) / 2; return [c.t + 0.5, (c.t + c.b) / 2, c.b - 0.5].some((y) => act(document.elementFromPoint(x, y)) === e); };
  if (o.safe[0] || o.safe[1]) { if (!cover) add('safe-area', 'viewport 没写 viewport-fit=cover：iPhone 上 env(safe-area-*) 一直是 0，刘海和 Home 条那块由系统空着');
    else for (const e of ctrls) {
      if (o.safe[0] && exposed(e, 0, o.safe[0])) add('safe-area', name(e) + ' 压在状态栏下面');
      else if (o.safe[1] && exposed(e, vh - o.safe[1], vh)) add('safe-area', name(e) + ' 压在 Home 条上'); } }

  // ⑦ 对话区净高：沿对话区中线逐 2px 打点，点中的是对话本身（不是叠在上面的回到最新、等你跳转条、吸顶或固定的东西）才算
  let read = null; const bars = {};
  for (const [k, sel] of [['top', '.cv .mtop'], ['dock', '.cv .mdock']]) { const e = document.querySelector(sel); if (e && shown(e)) bars[k] = Math.round(e.getBoundingClientRect().height); }
  const feed = [...document.querySelectorAll('.cv .feed')].find((e) => shown(e) && !e.closest('.kp-off'));
  if (o.conv && feed) { const r = feed.getBoundingClientRect(); const x = Math.round((r.left + r.right) / 2); read = 0;
    for (let y = Math.max(0, Math.ceil(r.top)); y < Math.min(vh, r.bottom); y += 2) { const hit = document.elementFromPoint(x, y);
      if (!hit || !feed.contains(hit) || hit.closest('.to-latest, .ask-jump-wrap, .livepill')) continue;
      let floating = false; for (let p = hit; p && p !== feed; p = p.parentElement) { const q = cs(p).position; if (q === 'fixed' || q === 'sticky') { floating = true; break; } }
      if (!floating) read += 2; }
    if (o.keyboard && read < o.minRead) add('keyboard', '键盘弹起后对话区只剩 ' + read + 'px（要 ≥ ' + o.minRead + 'px；页头 ' + (bars.top || 0) + 'px、底部 ' + (bars.dock || 0) + 'px）' + (document.querySelector('.cv.kb-open') ? '' : '，页面没进键盘态')); }

  // ⑧ 右下角浮标区（自托管无平台浮标时，对话发送键贴底右属设计如此；带平台浮标时照量）
  const badgeOn = !!document.querySelector('.cv.has-plat-badge');
  const zone = { l: vw - o.corner[0], t: vh - o.corner[1], r: vw, b: vh };
  for (const e of document.querySelectorAll('.btn.pri, button.pri, [data-testid=switch-confirm], button[type=submit], .send')) {
    if (e.closest('.kp-off') || !shown(e)) continue;
    if (e.classList.contains('send') && e.closest('.mcomp') && !badgeOn) continue;
    const r = R(e.getBoundingClientRect()); const a = area(r); if (!a) continue;
    const cx = (r.l + r.r) / 2, cy = (r.t + r.b) / 2; const covered = area(cap(r, zone)) / a;
    if ((cx >= zone.l && cy >= zone.t && cx <= vw && cy <= vh) || covered >= 0.5) add('corner', name(e) + ' 在右下角浮标区，被盖 ' + Math.round(covered * 100) + '%'); }

  // ⑨ 列表行对齐：占满一行宽的行（链接、按钮）里的字、图标、图片和状态点这类画出来的空元素，整体被居中，或者竖排的某一层被居中，
  //    或者伸过行的右内边距。手机看板「在做」曾挂着电脑那行的类，跟着它的 align-items:center 整块居中、长的第二行顶出屏幕；
  //    静态规则（phone-rules 的 column-align）只认写死的 className，这里量画出来的样子：祖先传下来的 text-align、拼出来的类都算。
  //    滚出屏幕的行也量（「在做」常在折下面），字和图标只按行里面（到行为止）的横向裁切算；
  //    横排又写明 justify-content:center 的（提交、回看板这类按钮）是有意居中，不量
  const ROW = 'a[href], [role=link], [role=button], [role=option], [role=menuitem], button';
  const px = (v) => parseFloat(v) || 0;
  const paints = (e) => { const s = cs(e); return s.backgroundColor !== 'rgba(0, 0, 0, 0)' || s.backgroundImage !== 'none' || px(s.borderTopWidth) > 0 || s.boxShadow !== 'none'; };
  const span = (xs) => xs.reduce((u, x) => ({ l: Math.min(u.l, x.l), r: Math.max(u.r, x.r) }), { l: Infinity, r: -Infinity });
  for (const row of document.querySelectorAll(ROW)) {
    const par = row.parentElement;
    if (!par || row.closest('.kp-off') || par.closest(ROW) || !shown(row) || inText(row)) continue;
    const s = cs(row), ps = cs(par), r = row.getBoundingClientRect();
    if (r.width < 240 || r.height < 1 || r.width < (par.clientWidth - px(ps.paddingLeft) - px(ps.paddingRight)) * 0.9) continue;
    if (/flex/.test(s.display) && !/column/.test(s.flexDirection) && /center/.test(s.justifyContent)) continue;
    let cl = r.left + px(s.borderLeftWidth) + px(s.paddingLeft), cr = r.right - px(s.borderRightWidth) - px(s.paddingRight);
    const free = (e) => { for (let p = e; p && p !== row; p = p.parentElement) { const q = cs(p).position; if (q === 'absolute' || q === 'fixed') return false; } return true; };
    // 行里只有一个占满宽度的包裹层（简报条那种内边距写在里层的）：往里找到真正排内容的那层，按它的内边距量
    let box = row;
    for (;;) { const only = [...box.children].filter((k) => shown(k) && free(k)); if (only.length !== 1) break;
      const k = only[0], q = k.getBoundingClientRect(), ks = cs(k); if (q.left > cl + 1 || q.right < cr - 1) break;
      cl = q.left + px(ks.borderLeftWidth) + px(ks.paddingLeft); cr = q.right - px(ks.borderRightWidth) - px(ks.paddingRight); box = k; }
    const clip = (e, q) => { let l = q.left, rr = q.right;
      for (let p = e; p && p !== par; p = p.parentElement) if (cs(p).overflowX !== 'visible') { const b = p.getBoundingClientRect(); l = Math.max(l, b.left); rr = Math.min(rr, b.right); }
      return rr - l > 1 ? { e, l, r: rr } : null; };
    const marks = [];
    const tw = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    for (let n = tw.nextNode(); n; n = tw.nextNode()) { const p = n.parentElement; if (!n.nodeValue.trim() || !p || !shown(p) || !free(p)) continue;
      const range = document.createRange(); range.selectNodeContents(n);
      for (const q of range.getClientRects()) { const m = q.height > 1 && clip(p, { left: q.left + 0.5, right: q.right - 0.5 }); if (m) marks.push(m); } }
    for (const e of row.querySelectorAll('*')) { if (!shown(e) || !free(e) || (e.parentElement && e.parentElement.closest('svg'))) continue;
      const tag = e.tagName.toLowerCase(); if (tag !== 'svg' && tag !== 'img' && (e.childElementCount || e.textContent.trim() || !paints(e))) continue;
      const q = e.getBoundingClientRect(); const m = q.width >= 2 && q.height >= 2 && clip(e, q); if (m) marks.push(m); }
    if (marks.length < 2) continue;
    const whole = span(marks);
    const mid = (u) => u.l - cl >= 8 && Math.abs((u.l - cl) - (cr - u.r)) <= 3;
    if (whole.r > cr + 1.5) { add('align', name(row) + ' 内容伸过右内边距 ' + Math.round(whole.r - cr) + 'px'); continue; }
    if (mid(whole)) { add('align', name(row) + ' 整行内容居中，左右各空 ' + Math.round(whole.l - cl) + 'px'); continue; }
    const kids = [...box.children].filter((k) => shown(k) && free(k)).map((k) => [k, k.getBoundingClientRect()]).sort((a, b) => a[1].top - b[1].top);
    if (kids.length < 2 || kids.some(([, q], i) => i > 0 && q.top < kids[i - 1][1].bottom - 1)) continue;  // 不是上下摞着的几层
    const off = kids.find(([k]) => { const own = marks.filter((x) => k.contains(x.e)); return own.length > 0 && mid(span(own)); });
    if (off) add('align', name(row) + ' 里竖排的一层 ' + name(off[0]) + ' 居中'); }

  const counts = {}; const lists = {};
  for (const [k, v] of Object.entries(out)) { counts[k] = v.length; lists[k] = v.length > 40 ? [...v.slice(0, 40), '…另 ' + (v.length - 40) + ' 处'] : v; }
  return { counts, lists, read, bars, cover, kb: !!document.querySelector('.cv.kb-open'),
           coarse, path: location.pathname + location.search, title: ((document.querySelector('.cv .mtop h1, .cv .main .hd h1') || {}).textContent || '').trim().slice(0, 40) };
}"""
# 冷启动那几下：对话有几条、有没有骨架、是不是只写着「载入对话…」
COLD_LOOK = """() => ({ msgs: document.querySelectorAll('.cv .feed .msg').length, skeleton: !!document.querySelector('.cv [class*=skel]'),
  waiting: !!document.querySelector('.cv .feed-wait, .cv .sync-wait'), list: !!document.querySelector('.cv .scroll .rps') })"""
VISIBLE_LINK = "(h) => [...document.querySelectorAll('a[href]')].some((a) => a.getAttribute('href') === h && a.checkVisibility())"
CLICK_LINK = "(h) => [...document.querySelectorAll('a[href]')].find((a) => a.getAttribute('href') === h && a.checkVisibility())?.click()"
BACK = '.cv .mtop button[aria-label="返回"]'


def visit(page, url):
    """打开一页：DOM 好了就算（数据到没到由 settle 等），30 秒没打开再试一次；还打不开返回原因，打开了返回空串"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    why = ""
    for _ in range(2):
        try:
            page.goto(url, wait_until="domcontentloaded")
            return ""
        except PlaywrightTimeout as error:
            why = str(error).splitlines()[0]
    return why


def shot(page, path):
    """截一张进图册（按 CSS 像素）；30 秒没截成再截一次，还不成返回原因（图册缺这张，量到的照用），截成返回空串"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    why = ""
    for _ in range(2):
        try:
            page.screenshot(path=str(path), scale="css")
            return ""
        except PlaywrightTimeout as error:
            why = str(error).splitlines()[0]
    return why


def settle(page, talk=False):
    """等页面拿到线上快照（SETTLED；对话页 ``talk`` 还等对话载入，TALK_SETTLED），各等最多 8 秒，再等各滚动区停住（最多 3 秒）
    和 MATRIX_SETTLE：量的是数据到齐、动画放开、滚到位以后的样子。没等到返回 False（照样往下量，phone.json 里这页记
    settled false，汇总时列出来）。"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    try:
        page.wait_for_function(SETTLED, timeout=8000)
        if talk:
            page.wait_for_function(TALK_SETTLED, timeout=8000)
    except PlaywrightTimeout:
        return False
    was = page.evaluate(SCROLLS)
    for _ in range(12):
        page.wait_for_timeout(250)
        now = page.evaluate(SCROLLS)
        if now == was:
            break
        was = now
    page.wait_for_timeout(MATRIX_SETTLE)
    return True


def cold_start(fresh, base):
    """⑨ 专项冷启动：对话接口压住 3 秒，新上下文（什么都没缓存）和同一上下文再开一次，各在 300/800/1500ms 看对话区；放开以后
    负责人的轮次要出来。返回 {counts, lists, samples}。"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    found = []
    context, page = fresh()
    held = []

    def hold(route):  # 先不放行：800ms 时还没有对话，看页面拿什么占着
        held.append(route)

    page.route("**/api/topics/*/turns*", hold)
    samples = {}
    for run in ("cold", "warm"):
        started = time.monotonic()
        if run == "cold":
            page.goto(base + f"/projects/{PID}", wait_until="commit")
        else:
            page.reload(wait_until="commit")
        for at in (300, 800, 1500):
            page.wait_for_timeout(max(0, at - (time.monotonic() - started) * 1000))
            samples[f"{run}@{at}"] = page.evaluate(COLD_LOOK)
        while held:
            held.pop().continue_()
        page.unroute("**/api/topics/*/turns*")
        settle(page, talk=True)
        try:  # 放开以后给 10 秒：负责人的轮次要出来
            page.wait_for_function("() => !!document.querySelector('.cv .feed .msg')", timeout=10000)
        except PlaywrightTimeout:
            pass  # 没出来照实记在 samples 里，下面算一处红灯
        samples[f"{run}@end"] = page.evaluate(COLD_LOOK)
        page.route("**/api/topics/*/turns*", hold)
        at800 = samples[f"{run}@800"]
        if not at800["msgs"] and not at800["skeleton"]:
            found.append("冷启动 800ms 时对话区还空着（没有缓存的上一屏，也没有骨架）" if run == "cold"
                         else "再打开一次也没用上缓存：800ms 时对话区还空着")
        if not samples[f"{run}@end"]["msgs"] or samples[f"{run}@end"]["list"]:
            found.append(f"{'冷' if run == 'cold' else '热'}启动放开以后 10 秒，负责人的轮次还没出来")
    while held:
        held.pop().continue_()
    context.close()
    return {"counts": {"cold-start": len(found)}, "lists": {"cold-start": found}, "samples": samples}


def deep_link(fresh, base):
    """⑩ 从链接直接打开专项里的话题，按页头返回两次内要到一级页；从一个专项到另一个专项两次点击内要到。返回 {counts, lists, steps}。"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    found = []
    context, page = fresh()
    visit(page, base + "/topics/" + "7" * 32)
    settle(page)
    went = []
    for _ in range(2):
        back = page.locator(BACK).first
        try:  # 冷启动时页面可能还在载入：等返回键出来，最多 8 秒
            back.wait_for(state="visible", timeout=8000)
        except PlaywrightTimeout:
            break
        back.click()
        page.wait_for_timeout(1200)
        went.append(page.evaluate("location.pathname"))
        if went[-1] in FIRST_LEVEL:
            break
    if not went or went[-1] not in FIRST_LEVEL:
        found.append(f"从链接打开专项里的话题，返回两次还没到一级页：{' → '.join(went) or '页头没有返回键'}")
    home, there = f"/projects/{PID}", f"/projects/{STRESS_PID}"
    visit(page, base + home)
    settle(page)
    clicks = 1 if page.evaluate(VISIBLE_LINK, there) else None
    recent_clicks = None
    # 方向 B：点可见的切换圆钮或页头标题按钮打开 SwitcherSheet，检查 2 下直达另一专项与最近打开胶囊
    if clicks is None:
        trigger = page.locator(':is([data-testid="phone-switch-inline"], [data-testid="phone-switch-float"], [data-testid="mtop-switcher-btn"]):visible').first
        if trigger.count() and trigger.is_visible():
            trigger.click()
            page.wait_for_timeout(400)
            if page.evaluate(VISIBLE_LINK, there):
                clicks = 2
            if page.locator('[data-testid="switcher-recent-item"]').count() > 0:
                recent_clicks = 2
    if clicks is None:
        hrefs = page.evaluate("""() => [...new Set([...document.querySelectorAll('a[href]')].filter((a) => { const r = a.getBoundingClientRect();
            return a.checkVisibility() && r.bottom > 0 && r.top < innerHeight && a.getAttribute('href').startsWith('/'); }).map((a) => a.getAttribute('href')))]""")
        for first in [BACK, *hrefs]:  # 首屏看得见的站内链接，一般十几个
            visit(page, base + home)
            settle(page)
            if first == BACK:
                back = page.locator(BACK).first
                if not back.count() or not back.is_visible():
                    continue
                back.click()
            else:
                page.evaluate(CLICK_LINK, first)
            page.wait_for_timeout(1200)
            if page.evaluate(VISIBLE_LINK, there):
                clicks = 2
                break
    if clicks is None:
        found.append("从一个专项到另一个专项，两次点击内到不了")
    if recent_clicks is None:
        found.append("通过切换面板点最近打开，两次点击内到不了")
    context.close()
    return {"counts": {"deep-link": len(found)}, "lists": {"deep-link": found}, "steps": {"back": went, "switch_clicks": clicks, "recent_clicks": recent_clicks}}


def matrix_run(job):
    """手机矩阵的一档视口、一种主题，在自己的进程里（自己的浏览器）跑：MATRIX_PAGES 每页量一遍 PROBE、截一张图进 album/<视口>/<主题>/，
    COLD、LINK 两档的深色再跑冷启动和深链。返回 {页: 量到的}。"""
    base, cookie, out, browser, size, theme, now, tabs = job
    from playwright.sync_api import sync_playwright
    options = MATRIX_SIZES[size]
    width, height = options["viewport"]["width"], options["viewport"]["height"]
    safe = SAFE_AREAS[size]
    album = Path(out) / "album" / size / theme
    album.mkdir(parents=True, exist_ok=True)
    found = {}
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(base + "/", timeout=30) as response:
        cover = "viewport-fit=cover" in response.read().decode("utf-8", "replace").replace(" ", "")
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))

        def fresh():
            context = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **options)
            context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
            context.add_init_script(MATRIX_INIT % json.dumps({"theme": theme, "tabs": tabs, "safe": safe}))
            context.clock.set_fixed_time(now)  # 相对时间（“7 分钟前”）每次一样，量出来的数才能和基线比
            page = context.new_page()
            if cover and any(safe):  # env(safe-area-inset-*)：iPhone 上页面开了 viewport-fit=cover 才不是 0
                context.new_cdp_session(page).send("Emulation.setSafeAreaInsetsOverride",
                                                   {"insets": {"top": safe[0], "bottom": safe[1], "left": 0, "right": 0}})
            return context, page

        context, page = fresh()
        for name, path in MATRIX_PAGES.items():
            typing = size == KEYBOARD and name in CONVERSATIONS
            page.set_viewport_size({"width": width, "height": KEYBOARD_FROM if typing else height})
            why = visit(page, base + path)
            if why:  # 这页这次没量成：不算红灯、不和基线比，汇总时列出来，退出码 1
                found[name] = {"counts": {}, "lists": {}, "error": why}
                continue
            settled = settle(page, talk=name in CONVERSATIONS)
            if name in MATRIX_OPEN:
                page.evaluate(MATRIX_OPEN[name])
                page.wait_for_timeout(600)
            if typing:
                box = page.locator(COMPOSER).first
                if box.count() and box.is_visible():
                    box.focus()
                    page.keyboard.insert_text(TYPED)
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(500)
            page.evaluate(FINISH)
            found[name] = page.evaluate(PROBE, {"safe": list(safe), "corner": list(CORNER), "minHit": MIN_HIT, "minRead": MIN_READ,
                                                "conv": name in CONVERSATIONS, "keyboard": size == KEYBOARD})
            found[name]["settled"] = settled
            found[name]["shot"] = shot(page, album / f"{name}.png")
        context.close()
        if theme == "dark" and size == COLD:
            found["cold"] = cold_start(fresh, base)
        if theme == "dark" and size == LINK:
            found["deeplink"] = deep_link(fresh, base)
        chromium.close()
    return found


def matrix_counts(results):
    """``results``（{(视口, 主题): {页: 量到的}}）里每个探针在每个「页@视口」的处数，深浅色取多的；只留不是 0 的，键排好序"""
    counts = {probe: {} for probe in PROBES}
    for (size, _theme), pages in results.items():
        for page, found in pages.items():
            for probe, n in found["counts"].items():
                key = f"{page}@{size}"
                if n:
                    counts[probe][key] = max(counts[probe].get(key, 0), n)
    return {probe: dict(sorted(rows.items())) for probe, rows in counts.items()}


def matrix_ratchet(counts, known, sizes):
    """和基线 ``known`` 比（只比这次量了的视口 ``sizes``）：(多了的, 少了的)，每项 (探针, 页@视口, 现在, 基线)"""
    more, fewer = [], []
    for probe in PROBES:
        now_rows, base_rows = counts.get(probe, {}), known.get(probe, {})
        for key in sorted(set(now_rows) | set(base_rows)):
            if key.rpartition("@")[2] not in sizes:
                continue
            now_n, base_n = now_rows.get(key, 0), base_rows.get(key, 0)
            if now_n > base_n:
                more.append((probe, key, now_n, base_n))
            elif now_n < base_n:
                fewer.append((probe, key, now_n, base_n))
    return more, fewer


def matrix_problems(results, more):
    """多出来的红灯写成人看的几行：哪个探针、哪页哪档，连同这页量到的那几处"""
    lines = []
    for probe, key, now_n, base_n in more:
        page, _, size = key.rpartition("@")
        seen = [w for (s, _t), pages in sorted(results.items()) if s == size and page in pages
                for w in pages[page]["lists"].get(probe, [])]
        lines.append(f"手机 {key} {PROBES[probe]}：{now_n} 处，基线 {base_n} 处（{'；'.join(dict.fromkeys(seen))}）")
    return lines


PHONE_GOLDEN = REPO / "tests" / "golden" / "phone-probes.json"


def phone_matrix(base, cookie, out, browser, now, sizes, write_known=False):
    """跑手机矩阵（每档视口、每种主题一个进程），写 phone.json，返回比基线多出来的红灯（--write-known 时改写基线、不报）。"""
    import concurrent.futures
    import multiprocessing
    from covey.core.butler import butler_topic_id
    tabs = [{"type": "butler", "key": butler_topic_id(CHAT)}, {"type": "project", "key": PID}, {"type": "project", "key": STRESS_PID},
            *({"type": "topic", "key": key} for key in ("7" * 32, "8" * 32, "5" * 32, "6" * 32, "9" * 32, "4" * 32, STRESS_ANSWER,
                                                        STRESS_LONG, "e" + "0" * 30 + "1"))]
    jobs = [(base, cookie, str(out), browser, size, theme, now, tabs) for size in sizes for theme in ("dark", "light")]
    with concurrent.futures.ProcessPoolExecutor(max_workers=len(jobs), mp_context=multiprocessing.get_context("spawn")) as pool:
        results = dict(zip([(job[4], job[5]) for job in jobs], pool.map(matrix_run, jobs)))
    counts = matrix_counts(results)
    known = json.loads(PHONE_GOLDEN.read_text(encoding="utf-8"))["lights"] if PHONE_GOLDEN.is_file() else {}
    failed = {f"{page}@{size}": f"手机 {page}@{size}/{theme} 没打开，这次没量：{got['error']}"
              for (size, theme), pages in sorted(results.items()) for page, got in pages.items() if got.get("error")}
    more, fewer = matrix_ratchet(counts, known, set(sizes))
    more, fewer = [row for row in more if row[1] not in failed], [row for row in fewer if row[1] not in failed]
    if write_known and failed:
        raise SystemExit("有页没打开，基线没改：\n" + "\n".join(failed.values()))
    if write_known:  # 这次没量的视口照旧留着；写的就是这次量到的，没有多出来、少了的
        merged = {probe: dict(sorted({**{k: v for k, v in known.get(probe, {}).items() if k.rpartition("@")[2] not in sizes},
                                      **counts[probe]}.items())) for probe in PROBES}
        PHONE_GOLDEN.write_text(json.dumps({"why": PHONE_WHY, "lights": merged}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        more, fewer = [], []
    (out / "phone.json").write_text(json.dumps({
        "sizes": sizes, "pages": MATRIX_PAGES, "probes": PROBES, "counts": counts,
        "more": [list(row) for row in more], "fewer": [list(row) for row in fewer],
        "results": {size: {theme: pages for (s, theme), pages in results.items() if s == size} for size in sizes}},
        ensure_ascii=False, indent=1), encoding="utf-8")
    late = sorted(f"{page}@{size}/{theme}" for (size, theme), pages in results.items() for page, got in pages.items()
                  if got.get("settled") is False)
    if late:
        print(f"这几页 8 秒内没等到线上快照，量的是当时的样子（{len(late)} 页）：" + "、".join(late))
    unshot = sorted(f"{page}@{size}/{theme}" for (size, theme), pages in results.items() for page, got in pages.items() if got.get("shot"))
    if unshot:
        print(f"这几页没截成图，图册里缺（{len(unshot)} 页）：" + "、".join(unshot))
    totals = {probe: sum(rows.values()) for probe, rows in counts.items()}
    print("手机矩阵红灯（深浅色取多的）：" + "，".join(f"{probe} {n}" for probe, n in totals.items()), out / "phone.json")
    if fewer:
        print("比基线少了（改好了：--write-known 把 tests/golden/phone-probes.json 收紧再提交）："
              + "；".join(f"{probe} {key} {base_n}→{now_n}" for probe, key, now_n, base_n in fewer))
    return [*failed.values(), *matrix_problems(results, more)]


PHONE_WHY = ("手机矩阵的红灯基线：探针 → 页@视口 → 处数（深浅色取多的），只减不增。scripts/web_shots.py --stability 比它，"
             "多了退出码 1；改好了加 --write-known 收紧（docs/testing.md 手机矩阵）")


def hosted_guard_problems(rows):
    """托管手机运行态（含 97×33 平台浮标与停止/排队双按钮）回归判定。"""
    bad = []
    for row in rows:
        size = row["size"]
        if not row.get("badge"):
            bad.append(f"托管浮标守卫 {size}: 注入平台浮标后未激活 .has-plat-badge")
        if not row.get("has_stop") or not row.get("has_queue"):
            bad.append(f"托管浮标守卫 {size}: 运行中话题未同时展示停止与排队双按钮")
        in_w = row.get("in_w", 0)
        if in_w < 120:
            bad.append(f"托管浮标守卫 {size}: 输入胶囊仅宽 {in_w}px（小于 120px）")
        if row.get("overlaps"):
            bad.append(f"托管浮标守卫 {size}: 底部按钮与平台浮标重叠（{'；'.join(row['overlaps'])}）")
    return bad


def header_guard_problems(rows):
    """桌面专项页头（1440/1024 挂「+ 新话题」与同步副文）防挤压回归判定。"""
    bad = []
    for row in rows:
        size = row["size"]
        if not row.get("has_new_btn"):
            bad.append(f"桌面专项页头守卫 {size}: 未挂载「+ 新话题」按钮")
        h1_w = row.get("h1_w", 0)
        if h1_w < 120:
            bad.append(f"桌面专项页头守卫 {size}: 长专项标题 h1 仅宽 {h1_w}px（小于 120px）")
        if row.get("overlap"):
            bad.append(f"桌面专项页头守卫 {size}: 状态胶囊与副文重叠（{row['overlap']}）")
    return bad


def hosted_and_header_guards(base, cookie, out, browser, now):
    """两项真实场景专项回归：托管带浮标窄屏运行双按钮（375/402）+ 桌面专项页头防挤压（1440/1024）。"""
    from playwright.sync_api import sync_playwright
    hosted_rows, header_rows = [], []
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(**({"executable_path": browser} if browser else {}))
        try:
            for size in ("375x667", "402x874"):
                safe = SAFE_AREAS[size]
                ctx = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **MATRIX_SIZES[size])
                ctx.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
                ctx.add_init_script(MATRIX_INIT % json.dumps({"theme": "dark", "tabs": [], "safe": safe}))
                ctx.clock.set_fixed_time(now)
                page = ctx.new_page()
                if any(safe):
                    ctx.new_cdp_session(page).send("Emulation.setSafeAreaInsetsOverride",
                                                   {"insets": {"top": safe[0], "bottom": safe[1], "left": 0, "right": 0}})
                def _with_contract(route):
                    resp = route.fetch()
                    body = json.loads(resp.body().decode("utf-8"))
                    if isinstance(body, dict) and isinstance(body.get("data"), dict):
                        body["data"]["contract"] = max(int(body["data"].get("contract") or 0), 78)
                    route.fulfill(response=resp, body=json.dumps(body, ensure_ascii=False))
                page.route("**/api/settings", _with_contract)
                visit(page, base + "/topics/" + "8" * 32)
                settle(page, talk=True)
                page.evaluate("""() => {
                  const host = document.querySelector('#root') || document.body;
                  const el = document.createElement('div');
                  el.setAttribute('data-custom-element', 'platform-watermark-mobile');
                  el.style.cssText = 'position:fixed;right:12px;bottom:12px;width:97px;height:33px;z-index:9999;pointer-events:auto;';
                  el.textContent = '平台浮标';
                  host.appendChild(el);
                }""")
                page.wait_for_timeout(350)
                row = page.evaluate("""() => {
                  const wm = document.querySelector('[data-custom-element="platform-watermark-mobile"]');
                  const wr = wm ? wm.getBoundingClientRect() : null;
                  const inp = document.querySelector('.cv.m .mcomp-bar .in');
                  const stop = document.querySelector('.cv.m .stopb');
                  const queue = document.querySelector('.cv.m [data-testid="composer-queue-send"]');
                  const send = document.querySelector('.cv.m .mcomp .send');
                  const overlaps = [];
                  const hit = (label, el) => {
                    if (!wr || !el || !el.checkVisibility()) return;
                    const r = el.getBoundingClientRect();
                    const ow = Math.min(r.right, wr.right) - Math.max(r.left, wr.left);
                    const oh = Math.min(r.bottom, wr.bottom) - Math.max(r.top, wr.top);
                    if (ow > 1 && oh > 1) overlaps.push(label + ' 叠 ' + Math.round(ow) + '×' + Math.round(oh));
                  };
                  hit('发送', send); hit('停止', stop); hit('排队', queue);
                  return {
                    badge: !!document.querySelector('.cv.m.has-plat-badge'),
                    in_w: inp ? Math.round(inp.getBoundingClientRect().width) : 0,
                    has_stop: !!(stop && stop.checkVisibility()),
                    has_queue: !!(queue && queue.checkVisibility()),
                    overlaps,
                  };
                }""")
                hosted_rows.append({"size": size, **row})
                ctx.close()
            for size, opts in (("desktop", SIZES["desktop"]), ("narrow", SCALE_SIZES["narrow"])):
                ctx = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **opts)
                ctx.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
                ctx.add_init_script("try { localStorage.setItem('covey.theme', 'dark'); localStorage.setItem('covey.lastWorkPath.v1', '/'); } catch (e) {}")
                ctx.clock.set_fixed_time(now)
                page = ctx.new_page()
                visit(page, base + f"/projects/{STRESS_PID}")
                settle(page, talk=True)
                row = page.evaluate("""() => {
                  const hd = [...document.querySelectorAll('.cv .main .hd')].find((e) => !e.closest('.kp-off'));
                  const h1 = hd ? hd.querySelector('h1') : null;
                  const pill = hd ? hd.querySelector('.l1 .pill') : null;
                  const goal = hd ? hd.querySelector('.goal') : null;
                  const newBtn = hd ? hd.querySelector('[data-testid="project-new-topic-btn"]') : null;
                  if (goal && !goal.textContent.includes('正在同步')) goal.textContent = '正在同步 · ' + goal.textContent;
                  const overlap = (() => {
                    if (!pill || !goal || !pill.checkVisibility() || !goal.checkVisibility()) return '';
                    const r1 = pill.getBoundingClientRect(), r2 = goal.getBoundingClientRect();
                    const ow = Math.min(r1.right, r2.right) - Math.max(r1.left, r2.left);
                    const oh = Math.min(r1.bottom, r2.bottom) - Math.max(r1.top, r2.top);
                    return ow > 1 && oh > 1 ? 'pill×goal ' + Math.round(ow) + '×' + Math.round(oh) : '';
                  })();
                  return {
                    h1_w: h1 ? Math.round(h1.getBoundingClientRect().width) : 0,
                    has_new_btn: !!(newBtn && newBtn.checkVisibility()),
                    overlap,
                  };
                }""")
                header_rows.append({"size": size, **row})
                ctx.close()
        finally:
            chromium.close()
    bad = [*hosted_guard_problems(hosted_rows), *header_guard_problems(header_rows)]
    (out / "guards.json").write_text(
        json.dumps({"hosted": hosted_rows, "header": header_rows, "problems": bad}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return bad


# 改前改后对比（--against，docs/testing.md 改样式不改样子）：同一个服务、同一份演示数据、钉住的时钟，改前那份只换前端静态文件。
# 四档宽度：电脑 1440、窄电脑 1024、手机 390（iPhone 14–16）和 402（iPhone 18 Pro，手机矩阵的主基准）
AGAINST_SIZES = {"desktop": SIZES["desktop"], "narrow": SCALE_SIZES["narrow"], "phone": SIZES["phone"], "402x874": MATRIX_SIZES["402x874"]}
# The custom properties on the page (the root's and every element's in the body): those only the newer page has are left
# out of the comparison (a token added and read nowhere draws nothing; one that is read shows in what reads it).
CUSTOM_NAMES = """() => { const out = new Set(); for (const el of [document.documentElement, ...document.body.querySelectorAll('*')]) {
    const st = getComputedStyle(el); for (let i = 0; i < st.length; i += 1) if (st[i].startsWith('--')) out.add(st[i]); }
  return [...out]; }"""
# Every element's computed style (and of its ::before/::after when drawn) but the custom properties in ``skip``, hashed:
# index -> [what it is, hash].
STYLE_PRINT = """(skip) => { const leave = new Set(skip); const h = (s) => { let x = 2166136261; for (let i = 0; i < s.length; i += 1) { x ^= s.charCodeAt(i);
    x = Math.imul(x, 16777619); } return (x >>> 0).toString(36); };
  const one = (st) => { const names = []; for (let i = 0; i < st.length; i += 1) if (!leave.has(st[i])) names.push(st[i]);  // custom properties come in no set order
    return names.sort().map((n) => n + ':' + st.getPropertyValue(n)).join(';'); };
  return [...document.body.querySelectorAll('*')].map((el) => { let s = one(getComputedStyle(el));
    for (const p of ['::before', '::after']) { const st = getComputedStyle(el, p); if (st.content && st.content !== 'none') s += p + one(st); }
    return [el.tagName.toLowerCase() + (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/).join('.') : ''), h(s)]; }); }"""
STYLE_OF = """([at, skip]) => { const leave = new Set(skip); const els = [...document.body.querySelectorAll('*')]; const one = (st, p, o) => {
    for (let k = 0; k < st.length; k += 1) if (!leave.has(st[k])) o[p + st[k]] = st.getPropertyValue(st[k]); return o; };
  return at.map((i) => { const o = one(getComputedStyle(els[i]), '', {});
    for (const p of ['::before', '::after']) { const st = getComputedStyle(els[i], p); if (st.content && st.content !== 'none') one(st, p, o); }
    return o; }); }"""
# Animations held still before both are measured and shot: the ones that end, at their end; the endless ones (a spinner,
# a pulse), paused at their start. Else the two pages, a moment apart, catch them at different frames.
HOLD = """() => { for (const a of document.getAnimations()) { try { const end = a.effect && a.effect.getComputedTiming().endTime;
    if (Number.isFinite(end)) a.finish(); else { a.pause(); a.currentTime = 0; } } catch (e) {} } }"""


# The build's moment in its index.html (web/vite-web-build.ts): a page older than the server's shows 网页有新版本.
BUILD_META = re.compile(r'(<meta name="covey-web-build" content=")(\d+)(")')


def static_router(before, build):
    """A Playwright route handler that serves the page's own files (index.html, /assets, the public ones) from ``before``
    (an older build's dist-selfhost/client) and lets the API through to the running server. index.html says it was built
    at ``build`` (the server's own build's moment), so the older page is not taken for one opened before a release."""
    import urllib.parse

    def serve(route):
        path = urllib.parse.urlsplit(route.request.url).path
        if path.startswith(("/api/", "/openapi/")) or path == "/healthz":
            return route.continue_()
        file = (before / path.lstrip("/")).resolve()
        if not (file.is_file() and before in file.parents):
            if path.startswith("/assets/"):
                return route.fulfill(status=404, body="")
            file = before / "index.html"  # The page's routes, as the server's view controller answers them.
        if file.name == "index.html" and file.parent == before:
            html = BUILD_META.sub(lambda m: m.group(1) + build + m.group(3), file.read_text(encoding="utf-8"))
            return route.fulfill(body=html, content_type="text/html; charset=utf-8")
        return route.fulfill(path=str(file))
    return serve


# A pixel whose every channel moved by this much or less is the same pixel: the edge of a turning ring or of a glyph,
# antialiased a step lighter or darker from one paint to the next (seen: 9 pixels, each off by 1 or 2 of 255).
NOISE = 2


def picture_change(old, new):
    """Two screenshots (PNG paths) -> None when no pixel moved by more than NOISE in any channel, else (changed pixels,
    their box, a diff image with them in red)."""
    from PIL import Image, ImageChops
    a, b = Image.open(old).convert("RGB"), Image.open(new).convert("RGB")
    if a.size != b.size:
        return (max(a.size[0] * a.size[1], b.size[0] * b.size[1]), (0, 0, *a.size), None)
    red, green, blue = ImageChops.difference(a, b).split()
    mask = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda v: 255 if v > NOISE else 0)
    box = mask.getbbox()
    if box is None:
        return None
    changed = mask.histogram()[255]
    marked = Image.blend(b, Image.new("RGB", b.size, (0, 0, 0)), 0.6)
    marked.paste(Image.new("RGB", b.size, (255, 40, 40)), mask=mask)
    return changed, box, marked


def style_changes(before_prints, after_prints, before_styles, after_styles):
    """The two pages' STYLE_PRINTs -> what differs: elements in a different order or number, or the computed properties
    of the first few elements that differ (before_styles/after_styles: index list -> their STYLE_OF)."""
    if [what for what, _ in before_prints] != [what for what, _ in after_prints]:
        where = [[one[0][:80], two[0][:80]] for one, two in zip(before_prints, after_prints) if one[0] != two[0]][:3]
        return {"dom": f"元素不一样：改前 {len(before_prints)} 个，改后 {len(after_prints)} 个", "where": where}
    at = [i for i, (one, two) in enumerate(zip(before_prints, after_prints)) if one[1] != two[1]]
    if not at:
        return {}
    shown = at[:5]
    olds, news = before_styles(shown), after_styles(shown)
    return {"elements": len(at), "first": [
        {"element": before_prints[i][0][:80],
         "props": {k: [old.get(k), new.get(k)] for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)}}
        for i, old, new in zip(shown, olds, news)]}


def text_change(before, after):
    """Two pages' text (innerText) -> None when the same, else the first line that differs, as [before, after]."""
    if before == after:
        return None
    one, two = before.splitlines(), after.splitlines()
    for a, b in zip(one, two):
        if a != b:
            return [a[:80], b[:80]]
    return [f"{len(one)} 行", f"{len(two)} 行"]


def compare(base, cookie, out, browser, pages, against, current, now, sizes):
    """Each page at each of ``sizes`` (AGAINST_SIZES' names) and theme, as ``against``'s files draw it and as ``current``'s (this build's) do, on the same
    server and data, both pages' files from their directory the same way, the page's clock (Date) held at the demo's
    ``now``: their screenshots pixel by pixel and every element's computed style. A pair that differs is shot again, the
    other one first, and once more: only what differs every time is a change (the first, when a later one agrees, is noted
    as unsteady).
    -> what differs (empty: no change)."""
    from playwright.sync_api import sync_playwright
    paths = {**PAGES, **EXTRA, "running": STABLE_PAGES["running"]}
    report, bad = {}, []
    build = BUILD_META.search((current / "index.html").read_text(encoding="utf-8")).group(2)

    def take(page, name, path):
        page.goto(base + paths[name], wait_until="networkidle")
        page.wait_for_timeout(1500)
        if name in PREPARE:
            page.evaluate(PREPARE[name])
            page.wait_for_timeout(300)
        focus = page.locator(FOCUS[name]).first if name in FOCUS else None
        if focus is not None and focus.count() and focus.is_visible():
            focus.scroll_into_view_if_needed()
        page.evaluate("() => document.fonts.ready")
        page.evaluate(HOLD)
        names = set(page.evaluate(CUSTOM_NAMES))
        words = page.evaluate("() => document.body.innerText")
        page.screenshot(path=str(path), animations="disabled", caret="hide")
        return path, names, words

    with sync_playwright() as pw:
        # Text antialiased one way everywhere (grayscale), on a layer of its own or not: else a block that is a layer in one
        # paint and not in the next draws its CJK glyphs a shade apart.
        chromium = pw.chromium.launch(args=["--disable-lcd-text", "--font-render-hinting=none"],
                                      **({"executable_path": browser} if browser else {}))

        def fresh(options, theme, files):
            """A page of its own (nothing a page before it left in the browser's storage), files from ``files``."""
            context = chromium.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", **options)
            context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
            context.add_init_script(f"try {{ localStorage.setItem('covey.theme', '{theme}'); localStorage.setItem('covey.lastWorkPath.v1', '/'); }} catch (e) {{}}")
            context.clock.set_fixed_time(now)  # Seconds: relative times read the same in both.
            context.route("**/*", static_router(files, build))
            return context.new_page()

        for size in sizes:
            options = AGAINST_SIZES[size]
            for theme in ("dark", "light"):
                for name in pages:
                    key = f"{name}-{size}-{theme}"
                    unsteady, pairs = None, {}
                    for order in (("before", "after"), ("after", "before"), ("before", "after")):
                        for each in pairs.values():
                            each.context.close()
                        pairs = {"before": fresh(options, theme, against), "after": fresh(options, theme, current)}
                        shot = {side: take(pairs[side], name, out / f"{side}-{key}.png") for side in order}
                        seen = picture_change(shot["before"][0], shot["after"][0])
                        added = sorted(shot["after"][1] - shot["before"][1])
                        # The screenshot let the endless animations run again: held still once more before the styles are read
                        prints = {side: pairs[side].evaluate(HOLD) or pairs[side].evaluate(STYLE_PRINT, added) for side in pairs}
                        styles = style_changes(prints["before"], prints["after"],
                                               lambda at: pairs["before"].evaluate(STYLE_OF, [at, added]),
                                               lambda at: pairs["after"].evaluate(STYLE_OF, [at, added]))
                        moved = text_change(shot["before"][2], shot["after"][2])
                        # Same elements, same styles, other words (a time, a list read a moment later): the pixels follow
                        # the words, not the styles.
                        shown = seen if styles or not moved else None
                        said = ([f"{seen[0]} 个像素不一样（{seen[1]}）"] if shown else []) + ([styles["dom"]] if "dom" in styles else []) \
                            + ([f"{styles['elements']} 个元素的样式不一样"] if "elements" in styles else [])
                        if not said:
                            break
                        unsteady = unsteady or "，".join(said)
                    report[key] = {"pixels": 0 if seen is None else seen[0], "box": None if seen is None else seen[1], **styles,
                                   **({"added": added} if added else {}),
                                   **({"unsteady": unsteady} if unsteady and not said else {}),
                                   **({"words": moved} if moved and seen and not said else {})}
                    if seen is not None and seen[2] is not None:
                        seen[2].save(out / f"diff-{key}.png")
                    if said:
                        bad.append(f"{key}: " + "，".join(said))
                    print(key, "DIFFERENT" if said else ("same (第一次不一样，重拍一样：" + unsteady + ")" if unsteady
                                                         else f"same (样式全一样，只有字不一样：{moved})" if moved and seen else "same"),
                          json.dumps(styles, ensure_ascii=False)[:600] if said else "", flush=True)
                    for each in pairs.values():
                        each.context.close()
        chromium.close()
    (out / "compare.json").write_text(json.dumps({"against": str(against), "pages": report, "problems": bad},
                                                 ensure_ascii=False, indent=1), encoding="utf-8")
    return bad


def install(out):
    """Install the README shots available in ``out`` into docs/media/screenshots: scaled down, 256 colours by octree
    (median cut merges the page's orange and red), each around 50-120 KB."""
    from PIL import Image
    for shot, (name, width) in README.items():
        source = out / shot
        if not source.is_file():
            continue
        image = Image.open(source).convert("RGB")
        image = image.resize((width, round(image.height * width / image.width)), Image.LANCZOS)
        image.quantize(colors=256, method=Image.Quantize.FASTOCTREE, kmeans=3, dither=Image.Dither.NONE).save(
            SHOTS_DIR / name, optimize=True)
        print(SHOTS_DIR / name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="where the shots go (and where --install takes them from)")
    parser.add_argument("--build", help="the self-hosted build (web/deploy/selfhost/build.sh's directory, with dist-selfhost/)")
    parser.add_argument("--browser", default="", help="a Chromium or headless_shell when Playwright has none of its own")
    parser.add_argument("--port", type=int, default=18741, help="the page's port on 127.0.0.1 (default 18741)")
    parser.add_argument("--pages", default=",".join(README_PAGES),
                        help=f"which of {', '.join([*PAGES, *EXTRA])} (default the README's: {', '.join(README_PAGES)})")
    parser.add_argument("--variants", action="store_true", help="the samples of assist and tidy too (VARIANTS)")
    parser.add_argument("--install", action="store_true", help="put the README's four into docs/media/screenshots (needs Pillow)")
    parser.add_argument("--against", default="",
                        help="an older self-hosted build (its directory, or its dist-selfhost/client): shoot --pages as it draws them and as --build does, "
                             "same server, data and clock; exit 1 when a pixel or an element's computed style differs")
    parser.add_argument("--stability", action="store_true",
                        help="shoot nothing: check the page holds still (first-screen shift, title height, no page scroll or zoom, 16px phone input); exit 1 when it does not")
    parser.add_argument("--sizes", default="",
                        help=f"--stability's phone matrix at only these sizes (default all: {', '.join(MATRIX_SIZES)}); "
                             f"--against's at only these (default all: {', '.join(AGAINST_SIZES)})")
    parser.add_argument("--write-known", action="store_true",
                        help="--stability: write the phone matrix's red lights as the baseline (tests/golden/phone-probes.json) instead of checking against it")
    parser.add_argument("--scale", action="store_true",
                        help="use realistic large-scale demo data (500 topics, 50 projects, 1000 butler turns, 200-step running topic) and check 1440/1024/390 first-screen + route switches")
    args = parser.parse_args(argv)
    out = Path(args.out).expanduser().resolve()
    if args.install:
        install(out)
        return 0
    if not args.build:
        parser.error("--build is needed to shoot")
    main_js = Path(args.build).expanduser().resolve() / "dist-selfhost" / "server" / "selfhost" / "main.js"
    if not main_js.is_file():
        parser.error(f"no {main_js}: build it first (bash web/deploy/selfhost/build.sh <dir>)")
    out.mkdir(parents=True, exist_ok=True)
    base = f"http://127.0.0.1:{args.port}"
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # Stopped from outside: the finally below still stops the server.
    with tempfile.TemporaryDirectory(prefix="covey-web-shots-") as scratch:
        scratch = Path(scratch)
        key_file = scratch / "key"
        key_file.write_text("demo-key-not-real-" + os.urandom(12).hex() + "\n")
        key_file.chmod(0o600)
        env = {**os.environ, "COVEY_WEB_PORT": str(args.port), "COVEY_WEB_DB_DIR": str(scratch / "db"),
               "COVEY_WEB_KEY_FILE": str(key_file), "COVEY_WEB_STATIC_DIR": str(main_js.parents[2] / "client"),
               "COVEY_WEB_TLS_DIR": str(scratch / "tls"), "DATABASE_URL": "", "NODE_ENV": "production"}
        with open(scratch / "server.log", "wb") as log:
            server = subprocess.Popen(["node", str(main_js)], cwd=str(main_js.parents[3]), env=env, stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            for _ in range(60):
                try:
                    call(base, "/healthz").read()
                    break
                except OSError:
                    time.sleep(1)
            else:
                raise SystemExit("the page did not start: " + (scratch / "server.log").read_text()[-2000:])
            state = scratch / "state"
            state.mkdir()
            now = time.time()
            demo_state(state, now)
            pages = [name for name in args.pages.split(",") if name]
            if args.stability:
                pages = [*pages, *(SCALE_DATA if args.scale else STABLE_DATA)]
            extra = demo_extra(state, now, scratch, pages)
            if args.scale:
                extra = [*extra, *demo_scale_items(now)]
            from unittest import mock

            from covey.app.proxy import owner_send
            # 代发要一个代答发送器（公司扩展才有）：演示里假装有，草稿才推到页面上
            drafts = mock.patch.object(owner_send, "available", return_value=True) if "drafts" in pages else contextlib.nullcontext()
            with drafts:
                print("pushed", push(state, base, key_file, now, extra), "items")
            if args.stability:
                cookie = login(base, key_file.read_text().strip())
                bad = stability(base, cookie, out, args.browser, scale=args.scale)
                print("\n".join(bad) if bad else "页面稳定：首屏位移、标题高度、整页滚动和缩放、对话从顶上排、设置里的控件、手机输入框和标签栏、控制台报错都在规矩内", out / "stability.json")
                if args.scale:
                    return 1 if bad else 0
                # 第二段，手机矩阵：它另要的数据推在第一段量完之后，第一段量的页面和以前一样
                from covey.core import web_sync
                stress, launch = demo_stress(now)
                extra = [web_sync.item("settings", web_sync.SETTINGS_KEY, {**each["data"], "launch": launch})
                         if each["type"] == "settings" and each["key"] == web_sync.SETTINGS_KEY else each
                         for each in demo_extra(state, now, scratch, [name for name in MATRIX_DATA if name not in pages], extra)]
                with drafts:
                    print("pushed", push(state, base, key_file, now, [*extra, *stress]), "items for the phone matrix")
                sizes = [size for size in args.sizes.split(",") if size] if args.sizes else list(MATRIX_SIZES)
                unknown = set(sizes) - set(MATRIX_SIZES)
                if unknown:
                    raise SystemExit(f"--sizes: no {', '.join(sorted(unknown))} (have {', '.join(MATRIX_SIZES)})")
                more = phone_matrix(base, cookie, out, args.browser, now, sizes, write_known=args.write_known)
                guards = hosted_and_header_guards(base, cookie, out, args.browser, now)
                if guards:
                    more = [*more, *guards]
                print("\n".join(more) if more else "手机矩阵与托管/页头守卫全部通过")
                return 1 if bad or more else 0
            if args.against:
                older = Path(args.against).expanduser().resolve()
                older = older / "dist-selfhost" / "client" if (older / "dist-selfhost" / "client").is_dir() else older
                if not (older / "index.html").is_file():
                    raise SystemExit(f"no index.html in {older}: --against takes an older build (bash web/deploy/selfhost/build.sh <dir>)")
                sizes = [size for size in args.sizes.split(",") if size] if args.sizes else list(AGAINST_SIZES)
                unknown = set(sizes) - set(AGAINST_SIZES)
                if unknown:
                    raise SystemExit(f"--sizes: no {', '.join(sorted(unknown))} (have {', '.join(AGAINST_SIZES)})")
                bad = compare(base, login(base, key_file.read_text().strip()), out, args.browser, pages, older,
                              main_js.parents[2] / "client", now, sizes)
                print("\n".join(bad) if bad else f"改前改后一样：{len(pages)} 页 × {'、'.join(sizes)} × 深浅色，像素和每个元素的样式都没变",
                      out / "compare.json")
                return 1 if bad else 0
            shoot(base, login(base, key_file.read_text().strip()), out, args.browser, pages, args.variants)
        finally:
            os.killpg(server.pid, signal.SIGTERM)  # Its whole process group (start_new_session).
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
