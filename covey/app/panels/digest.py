"""早晚汇总: at the times of day configured in ``main-thread.json`` (``digest_times``, HH:MM, comma separated, Asia/Shanghai), one card
at the top level of the owner's private chat listing what waits for the owner, what runs and what ended since the
digest before (cards/digest.py). Unset or empty it is 09:30,21:30 (core/quiet_hours.py DIGEST_DEFAULT); off (or a value
with no valid time) turns it off (docs/usage.md 早晚汇总): without a time there is no thread.

What it lists is read from the records, as the pinned board reads them (core/board_read.py read: the indexes of
questions/ and jobs/, no record lock, no Feishu call, the butler's topics left out), never from a model, and drawn as
the 看板 draws it (cards/digest.py: the conclusion band counts 要你处理 as the 看板 and 手上的事 count it, ``asked``, and
each topic is the same topic row, opening its card: ``url``, read before the card is built):
- 等你: 等我 as every reader counts it (core/board_read.py waits): each topic's newest question shown, the butler's
  and the leads' too, else its task waiting for 开始 on a launch card, asked within QUESTION_AGE (one day); those
  waiting longer are not listed one by one but as one line of topic numbers (``stale``), as on 手上的事. Each row
  keeps the card it is acted on (``card``): its T number, and its button on the 看板, open that card;
- 在做: each other topic's running job (board_read.order), the latest started first;
- 做完: each other topic's latest turn (not one cancelled before it ran: board_read.unrun) that ended after the
  digest before (``since``) and by this one's time, and every result the owner has not seen however old (有结果未看,
  pins.board_results: the board's rule, core/board_read.py unseen; ``older`` counts those that ended before
  ``since``), the latest first; one not 有结果未看 is marked 已看. What stopped is listed however long ago it ended, as
  要你处理 counts it (core/board_read.py Asks), and so are the projects a guard paused (``halted``) and, in the owner's
  private chat with 整理专项 on, its proposals waiting for his 好 (``pending``, listed under 等你).
- 专项 (话题优先 on, core/topic_first.py; ``progress_view``): in the owner's private chat each project at work with its 进度一行
  (app/project/project_facts.py progress_line), after 在做; it never makes a card be sent.
The topics the owner took off the board (pins.taken_off: the board's own reading of its record, kept with the board off
too: the page's and the butler's 不管了) are in none of it. With 手上的事 and the board on (overview.dismissable) the line of
old questions has 手上的事's button
这些都不用回答了 (cards/overview.py stale_line, its value's ``from`` "digest"). Its click is 手上的事's
(app/panels/overview.py claim: the owner's only, the topics taken off, 手上的事 redrawn), which hands it on once
acknowledged (Overview.handed, app/unified.py): ``dismissed`` redraws this card from the view saved when it was
sent, the line turned grey, 已撤下 N 个, with 撤销 (``undismissed``: the line gone and the old questions that still
wait back, Messenger.patch_card, outside the lock; a 看板 card is redrawn from a fresh view instead). A card sent before views
were saved is left as it is. All empty, the line of old questions too, nothing is sent (the time counts as done);
only that line, the card is sent: it is what the owner has to deal with.

<state>/digest.json keeps the last time sent (``last_slot``, epoch seconds), the send under way (``pending``:
the time, its view, card and Markdown, its idempotency key, tries) and the last SENT_KEPT cards sent (``sent``:
message id -> {slot, view}). A time is sent once (``due``): while it is the
latest past, not sent yet and at most CATCH_UP seconds ago, so a Bridge stopped over the time and back within the
hour sends it once, later it is skipped. The card is built and saved before it is sent, outside the lock (rule 1);
a send not confirmed is tried again RETRY seconds later with the same key and card, at most SEND_TRIES times
(Feishu's idempotency window and feishu/transport.py's receipts post nothing twice), then given up.

The day's last digest time (``last_of_day``: with 09:30 and 21:30, the 21:30 one) is the evening digest; in the owner's private
chat it has three parts more (``daily``): 本周找你 N 次 (app/panels/weekly_usage.py ``reached``: the week's questions and stops, counted
only) and 今天代答 (``proxy_view``, when there is a 代答 sender: today's replies sent and not sent); with COVEY_MEMORY=1 its
记忆：待审核 N 条 line (``review_view``) says how many items wait. 整理记忆 (``memory_tidy``) has a button, 撤销, and so has
话题 worktree (``worktrees_view``): the topic worktrees whose topic ended over a day ago, the 网页「工作空间」's own rule
(app/worktrees.py worktrees_page), with 清掉 (``worktree_click``: the owner's; of the ones this card listed, those that still may
go are removed without --force, their branches kept, and the card redrawn with what was done). The counts never make a card be
sent; what 整理记忆 put away does; worktrees to clean do not either.

看板 (the bot menu's BOARD_KEY, in every deployment, the digest off too) is cards/board.py's card at any time, 随时查看 · HH:MM in its title (the view's ``asked``): what waits and runs now, and what ended since the
last digest time (``last_slot``, ``board_since``; without the digest, the last day). It reads digest.json and never writes it: the times and their
sends go on as before. Nothing to list, the card says so (a click wants an answer). Its record is
<state>/BOARD_FOLDER/<token>.json (app/menu_panel.py), the view in ``digest``; the bot menu keeps one such card and a
second click on the newest folds and unfolds it in place (app/panels/bot_menu.py), unfolded with a fresh view. Its
这些都不用回答了 is handed on as the timed card's (``dismissed``), the card redrawn from the record's view. The small
buttons taken off the rows (cards/board.py RETIRED_KINDS) are answered in words when an older card's is clicked
(``retired_click``), the card redrawn without them. With the web page's address set (core/web_sync.py
page_url) its last line has 打开网页 (``web``), as the timed card's and 手上的事's do.
"""
from __future__ import annotations

import datetime
import re
import threading
import time
from concurrent import futures as concurrent_futures

from covey.app.panels import weekly_usage
from covey.app.panels.overview import dismissable
from covey.app.panels.pins import board_look, kept, laid, record_path, taken_off as taken_off_now
from covey.app import topic_links, worktrees
from covey.app.panels import bg_commands, owner_ledger, revisits
from covey.core import owner_ledger as ledger_record
from covey.app.project import project_facts
from covey.app.topic_links import link_for, linkify
from covey.app.form_cards import settle
from covey.app.menu_panel import MenuPanel
from covey.app.card_lanes import after_ack
from covey.app.worktrees import remove_worktree, still_prunable, worktree_target, worktrees_page
from covey.cards.board import KINDS as BOARD_KINDS, OPEN_KIND, RETIRED_KINDS, board_card
from covey.cards.digest import MEMORY_KIND, ORIGIN, WORKTREE_KIND, digest_card, digest_text, folded_board
from covey.core import (bg, board_read, knowledge, look, memory, night_auto_advance, projects, quiet_hours, topic_first,
                        turn_words, web_sync)
from covey.core import project_checklist, project_proposals
from covey.core import progress as turn_progress
from covey.core.board_read import ended_at, order, started_at, unrun
from covey.core.failure import LABELS as FAILURE_LABELS, failure_view
from covey.core.locks import resource_lock
from covey.core.loops import every
from covey.core.metrics import run_seconds, took_text
from covey.core.state import Unreadable, epoch_seconds, read_object, update_json, write_json
from covey.core.statuses import RUNNING, TERMINAL
from covey.core.store import directory_store
from covey.core.topics import label_title
from covey.feishu.messenger import CardWriteOp, deliver_card

RECORD = "digest.json"
ZONE = datetime.timezone(datetime.timedelta(hours=8))  # Asia/Shanghai, no summer time; no tz database needed.
TICK = 30
CATCH_UP = 3600
RETRY = 60
SEND_TRIES = 3
SENT_KEPT = 6  # Cards whose view is kept for 这些都不用回答了: three days at two a day.
LOOKBACK = 3 * 86400  # 做完 reaches back this far at most (board_read.read reads jobs written within it).
TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
LINK_READS = 6  # The 看板's links read at once (``Digest.urls``), as topic_links reads a text's T numbers.
BOARD_KEY = "digest_board"  # The bot menu's 看板 (docs/usage.md 机器人菜单).
BOARD_KIND = "digest-board"
BOARD_FOLDER = "digest-boards"  # Its cards' records (app/menu_panel.py).
BOARD_FAILED = "看板没能发出去，请稍后再点机器人菜单「看板」。"
BOARD_SCANNED = 20  # The newest board records ``dismissed`` looks a card up in.
WORKTREE_SECONDS = 20  # The evening digest waits this long for its worktree count (job records on the network disk can hang).
CLEAN_STALE = 600  # A 清掉 still marked running after this long (its process gone) may be clicked again.
CLEANING = "正在清理这些 worktree，删完这张卡会更新，不用再点。"  # 清掉 clicked again while it runs (``worktree_click``).


def parse_times(raw, log=lambda _: None):
    """The minutes after midnight that ``raw`` lists, sorted and each once; a part that is not HH:MM is logged."""
    minutes = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        match = TIME.fullmatch(part)
        if match is None:
            log(f"digest time ignored: {part!r} is not HH:MM")
            continue
        minutes.add(int(match.group(1)) * 60 + int(match.group(2)))
    return sorted(minutes)


def configured(log=lambda _: None, state_dir=None):
    """The digest times main-thread.json lists (``parse_times``; core/quiet_hours.py ``digest_times``: 09:30,21:30
    by default), [] when it is ``off``: the digest is off."""
    raw = quiet_hours.digest_times(state_dir)
    return parse_times(raw, log) if raw else []


def slots(times, now):
    """The digest times (epoch seconds) at or before ``now``, the latest last, over the last three days."""
    today = datetime.datetime.fromtimestamp(now, ZONE).date()
    found = []
    for back in (3, 2, 1, 0):
        day = today - datetime.timedelta(days=back)
        for minute in times:
            at = datetime.datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=ZONE).timestamp()
            if at <= now:
                found.append(at)
    return found


def due(times, now, last):
    """The time to send now, or None: the latest past one, if not sent (``last``) and at most CATCH_UP ago."""
    past = slots(times, now)
    if not past:
        return None
    slot = past[-1]
    if isinstance(last, (int, float)) and last >= slot:
        return None
    return slot if now - slot <= CATCH_UP else None


def last_of_day(times, slot) -> bool:
    """Whether ``slot`` is the day's last digest time of ``times``: the evening digest, which has the day's own parts."""
    at = datetime.datetime.fromtimestamp(slot, ZONE)
    return bool(times) and at.hour * 60 + at.minute == max(times)


def proxy_view(state_dir, now) -> dict:
    """今天代答 (Asia/Shanghai's day of ``now``): {sent, unsent}: the batches that went out today, and those whose last move
    today left them not sent (held for the owner, uncertain, failed); {} without a 代答 sender, or with 代答 off and nothing
    of today's."""
    from covey.app.proxy.proxy_send import available
    from covey.core import proxy as records
    if not available():
        return {}
    day = datetime.datetime.fromtimestamp(now, ZONE)
    start = datetime.datetime(day.year, day.month, day.day, tzinfo=ZONE).timestamp()
    sent = unsent = 0
    for batch in records.read_batches(state_dir, statuses=None):
        moves = [move for move in batch.get("history") or () if isinstance(move, list) and len(move) >= 2
                 and isinstance(move[1], (int, float))]
        if any(move[0] == "sent" and move[1] >= start for move in moves):
            sent += 1
        elif batch.get("status") in ("held", "uncertain", "failed") and moves and moves[-1][1] >= start:
            unsent += 1
    if not (sent or unsent or records.read_settings(state_dir).get("enabled")):
        return {}
    return {"sent": sent, "unsent": unsent}


def since_of(times, slot, last):
    """Where 做完 starts for ``slot``: the digest time before it, or the last one sent when that is earlier (times
    were missed), never more than LOOKBACK back."""
    before = [at for at in slots(times, slot) if at < slot]
    start = before[-1] if before else slot - 86400
    if isinstance(last, (int, float)) and last < start:
        start = last
    return max(start, slot - LOOKBACK)


clock_words = quiet_hours.clock_words  # When a time was, as the 看板 says it (core/quiet_hours.py); as ever, for what imports it here.


def board_since(times, now, last):
    """Where 看板's 做完 starts at ``now``: the last digest time done (``last``, digest.json's last_slot), else the latest
    past time, never more than LOOKBACK back."""
    past = slots(times, now)
    start = last if isinstance(last, (int, float)) else past[-1] if past else now - 86400
    return max(start, now - LOOKBACK)


def review_view(state_dir, log=lambda _: None) -> dict:
    """{"review": {pending, url}} when the memory has items waiting for the owner (app/web/web_memory.py overview ``counts.pending``,
    ``url`` the web page's 记忆, 待审核 on its top, with the web page on, else ''): the line ``记忆：待审核 N 条`` of the 早晚汇总. When
    every one waiting is the 工作空间's (常用路径建议, AGENTS.md 建议: app/web/web_memory.py WORKSPACE_TYPES), ``url`` is the 工作空间's
    instead, at those (B1, ?at=suggest). {} with none waiting, or when the memory cannot be read (the digest goes out without the line)."""
    from covey.app.web import web_memory
    from covey.cards.web_links import workspace_url

    if not web_memory.enabled():
        return {}  # COVEY_MEMORY=0: the digest is as it was without the memory.
    try:
        found = web_memory.overview(state_dir)
        pending = int(found["counts"]["pending"])
        theirs = sum(1 for item in found.get("review") or () if item.get("type") in web_memory.WORKSPACE_TYPES)
        url = workspace_url("suggest") if pending > 0 and theirs >= pending else web_memory.center_url()
    except Exception as exc:  # noqa: BLE001 - the digest goes out without the line
        log(f"digest review count unreadable: {type(exc).__name__}")
        return {}
    return {"review": {"pending": pending, "url": url}} if pending > 0 else {}


def worktrees_view(state_dir, now, log=lambda _: None) -> dict:
    """话题 worktree of the evening digest: {"worktrees": {count, paths}} of the topic worktrees whose topic ended over a day ago,
    as the 网页「工作空间」 offers them for cleaning (app/worktrees.py worktrees_page: its scan, its rule, PRUNE_MAX at most);
    ``paths`` are the paths under the worktree root that 清掉 takes. {} with none, or when it is not read within WORKTREE_SECONDS."""
    found = []

    def read():
        try:
            found.append(worktrees_page(state_dir, now))
        except Exception as exc:  # noqa: BLE001 - the digest goes out without it
            log(f"digest worktrees unreadable: {type(exc).__name__}")

    worker = threading.Thread(target=read, name="digest-worktrees", daemon=True)
    worker.start()
    worker.join(WORKTREE_SECONDS)
    if not found:
        if worker.is_alive():
            log(f"digest worktrees not read within {WORKTREE_SECONDS} s")
        return {}
    paths = [str(row["tail"]) for row in found[0].get("prunable") or () if isinstance(row, dict) and row.get("tail")]
    return {"worktrees": {"count": len(paths), "paths": paths}} if paths else {}


def web_view() -> dict:
    """{"web": the web page's address} with COVEY_WEB=1 and the address set (core/web_sync.py page_url): the 看板's and the
    早晚汇总's last line has 打开网页; {} otherwise, the card as it was."""
    url = web_sync.page_url()
    return {"web": url} if url else {}


def topic_label(state, topic_id):
    """(T number, the topic's title), '' for a topic without a number yet."""
    return label_title(state, topic_id, "（话题未知）")


def collect(state, chat, slot, since, now, *, board=False, asked=False):
    """The three parts' rows for ``chat`` (``view`` of cards/digest.py without links): {label, title, state,
    took, seen, topic}, a 等你 row's ``kind`` and ``card`` too, ``older`` (the 做完 rows of results not seen that ended
    before ``since``), and ``stale``, 等我 waiting over QUESTION_AGE (core/board_read.py waits), the topics taken off the
    board left out (app/panels/pins.py taken_off: kept with the board off too); ``board``: 手上的事 and the board are on
    (overview.dismissable), the stale line's button shown.
    ``asked``: for the 看板, which lists 要你处理 as 手上的事 counts it (core/board_read.py Asks): every topic whose result
    stopped however long ago it ended and no stop besides, and as 可能卡住 the running ones it names, so its band counts
    what 手上的事's says."""
    # One read of the indexes (core/board_read.py): with the board, the one its look judges too; the jobs judged
    # here are those read without the board's ``keep``.
    read = board_read.read(state, chat, now, keep=kept(state, chat) if laid() else ())
    looked = board_look(state, chat, now, read)  # 有结果未看, as the board has it (core/board_read.py), and 要你处理.
    unseen, off = looked.unseen, looked.dismissed
    jobs = [record for record in read.jobs if board_read.fresh(record, now) and record.get("topic_id") not in off]
    # 等你: 等我 as every reader counts it (core/board_read.py waits): the questions, the butler's and the leads' too,
    # and the tasks waiting for 开始, each with the card it is acted on; those waiting over QUESTION_AGE one line.
    ledger = owner_ledger.of(state, chat, now, looked, off=off)  # 等用户的账 (app/panels/owner_ledger.py), as every reader.
    found = ledger.waits
    asks = ledger.asks if asked else None

    def named(topic):
        """(label, title) of ``topic``: the butler or a lead asking at the top level by its speaker, no T number."""
        if not board_read.listed(topic, chat):
            return board_read.speaker_of(state, topic, chat) or "管家", ""
        return topic_label(state, topic)

    stale = [{"topic": wait.topic, "label": label, "title": title, "card": wait.card}
             for wait in found.stale for label, title in [named(wait.topic)]]

    def row(topic, state_words, took, seen_it=False):
        label, title = named(topic)
        return {"topic": topic, "label": label, "title": title, "state": state_words, "took": took, "seen": seen_it}

    newest = {}
    for record in read.jobs:
        topic = record.get("topic_id") or ""
        if topic and (topic not in newest or order(record) > order(newest[topic])):
            newest[topic] = record

    def phase_of(record) -> str:
        phase = " ".join(str((record or {}).get("phase") or "").split())
        return "" if phase in turn_words.UNSET_PHASES else phase

    waiting = []
    for wait in found.live:
        topic, record = wait.topic, wait.record
        took = f"等了 {took_text(now - wait.since)}"
        waited = f"等了 {turn_words.wait_words(now - wait.since)}"  # The 看板's grey line (docs/ui.md 7).
        if wait.kind == "start":
            waiting.append({**row(topic, turn_words.DIGEST_START, took), "kind": "start", "card": wait.card,
                            "line": turn_words.START_LINE, "meta": [waited]})
            continue
        if wait.kind == "plain_wait":
            waiting.append({**row(topic, turn_words.PLAIN_WAIT_LINE, took), "kind": "plain_wait", "card": wait.card,
                            "line": turn_words.PLAIN_WAIT_LINE, "meta": [waited]})
            continue
        ask = turn_words.ask_words(record)
        waiting.append({**row(topic, f"{turn_words.BOARD['waiting']}：{ask}" if ask else turn_words.BOARD["waiting"], took),
                        "kind": "question", "card": wait.card,
                        # The 看板's words (cards/board.py): what he is asked to decide, then how long it waited.
                        "line": f"要你定：{phase_of(newest.get(topic))}" if phase_of(newest.get(topic)) else
                        (f"要你定：{ask}" if ask else "有问题要你定"), "meta": [waited]})
    busy = {wait.topic for wait in found.live}

    running = {}
    for record in jobs:
        topic = record.get("topic_id") or ""
        if topic and topic not in busy and record.get("status") in RUNNING and (
                topic not in running or order(record) > order(running[topic])):
            running[topic] = record
    running_rows = []
    for topic, record in sorted(running.items(), key=lambda item: started_at(item[1]), reverse=True):
        phase = str(record.get("phase") or "")
        status = record.get("status")
        if status == "cancel_requested":
            words = "正在停…"
        elif phase and phase not in turn_words.UNSET_PHASES:
            words = phase
        else:
            words = turn_words.BOARD["queued" if status == "queued" else "running"]
        # The estimate or 可能卡住了 after the phase (core/progress.py board_words), the topic's earlier turns as read.
        found = turn_progress.progress(record, now=now, history=turn_progress.turn_seconds(
            [job for job in jobs if job.get("topic_id") == topic], exclude=record.get("job_id")))
        figures = turn_progress.board_words(found, now)
        words = " · ".join([words, *figures])
        ran = run_seconds(record.get("timings"), now=now) if status != "queued" else None
        # Steps as words, not a bar (docs/ui.md 4 progress: 话题行里不放，用“5/8 步”的文字代替).
        plan = (f"{found['plan_done']}/{found['plan_total']} 步"
                if found.get("plan_total") and found.get("plan_done") is not None else "")
        moved = found.get("last_activity_at")
        running_rows.append({**row(topic, words, f"已运行 {took_text(ran)}" if ran is not None else ""),
                             "line": f"现在：{phase_of(record)}" if phase_of(record) else
                             ("正在停…" if status == "cancel_requested" else turn_words.BOARD["queued" if status == "queued" else "running"]),
                             "meta": [plan, *(figure for figure in figures if "卡住" not in figure),
                                      f"{turn_progress.ago_words(now - moved)}有动静" if moved else "",
                                      f"已跑 {turn_words.wait_words(ran)}" if ran is not None else ""],
                             # Its task card: the 看板's row of one that may be stuck opens it (看看 is there).
                             "card": str(record.get("card_message_id") or ""),
                             "stuck": topic in asks.stuck if asks is not None else bool(found.get("maybe_stuck"))})
    busy |= set(running)

    ended = {}
    for record in jobs:
        topic = record.get("topic_id") or ""
        at = ended_at(record)
        if (topic and topic not in busy and record.get("status") in TERMINAL and not unrun(record)
                and since < at <= slot and int(record.get("job_id") or 0) > int(ended.get(topic, {}).get("job_id") or 0)):
            ended[topic] = record
    # Every result the owner has not seen is listed, however long ago it ended (the board's 有结果未看: its own
    # record, the one ``unseen`` has); the others only when they ended since the digest before. 已看: not unseen.
    unseen = {topic: record for topic, record in unseen.items() if ended_at(record) <= slot}  # As of its time.
    older = sum(ended_at(record) <= since for record in unseen.values())
    ended.update(unseen)
    if asks is not None:
        # 停住了 on the 看板 is what 要你处理 counts (core/board_read.py Asks): each topic whose result on the board stopped,
        # however long ago it ended; a stop it does not count (seen long ago, before the board, no task card) is not one.
        ended = {topic: record for topic, record in ended.items()
                 if look.record_tone(record) != "stopped" or topic in asks.stopped}
        ended.update({topic: record for topic, record in asks.stopped.items() if topic not in busy})
    done = []
    for topic, record in sorted(ended.items(), key=lambda item: ended_at(item[1]), reverse=True):
        took = run_seconds(record.get("timings"), now=ended_at(record))
        status = record["status"]
        line, meta, card = "", [f"用时 {turn_words.wait_words(took)}" if took is not None else ""], ""
        if status in ("failed", "cancelled", "interrupted"):  # 停住了 on the 看板: why, where it stopped, what next.
            failed = failure_view(record, now)
            line = board_read.ended_line(record, now)  # The same line 手上的事's 刚结束 row says.
            acts = (failed or {}).get("actions") or []
            step = FAILURE_LABELS.get(acts[0], "") if acts else ""
            meta = [f"{clock_words(ended_at(record), now)} 停", f"下一步：在任务卡上点「{step}」" if step else ""]
            card = str(record.get("card_message_id") or "")  # The 看板's row opens its task card (its buttons are there).
        elif status == "done":
            line = board_read.ended_line(record, now)
        done.append({**row(topic, turn_words.STATES.get(status, status), f"用时 {took_text(took)}" if took is not None else "",
                           topic not in unseen), "status": status, "line": line, "meta": meta, "card": card,
                     # 停住了, 已停止 (the owner's own stop), 有结果 or 做完 (core/look.py; cards/board.py groups by it).
                     "tone": look.record_tone(record, seen=topic not in unseen)})
    view = {"slot": slot, "since": since, "waiting": waiting, "stale": stale, "running": running_rows, "done": done,
            "older": older, "dismissable": bool(board and stale)}
    # What 对账 gave up sending (F-B14): nothing else says it, as a missing card is in no count (core/owner_ledger.py gave_up).
    try:
        unsent = [label_title(state, topic, "")[0] or "话题" for topic in ledger_record.gave_up(ledger_record.read(state), chat)]
    except (OSError, ValueError):
        unsent = []
    if unsent:
        view["unsent"] = unsent
    auto_rows = auto_advanced_view(state, chat, since, slot, read.jobs, off=off)
    if auto_rows:
        view["auto_advanced"] = auto_rows
    new = knowledge_view(state, since, slot)
    return {**view, **({"knowledge": new} if new else {})}


# The 早晚汇总's tone of each state of a card that went on by itself (core/night_auto_advance.py ``settled_state``).
AUTO_TONES = {night_auto_advance.OVERRIDDEN_STATE: "result", night_auto_advance.STOPPED_STATE: "cancelled",
              night_auto_advance.DONE_STATE: "result", night_auto_advance.FAILED_STATE: "stopped",
              night_auto_advance.RUNNING_STATE: "running", night_auto_advance.ADVANCED: "result"}


def auto_answered_in(state, chat, since, until, *, off=frozenset()) -> list:
    """(when, record) of each card of ``chat``'s topics on the board (not ``off``) that went on by itself (夜间托管 or 忙碌托管) in
    (since, until], newest first: when it was answered, or its stamp's time for a record from before ``answered_at``. Read from
    the questions' index in memory (core/store.py): the 早晚汇总 (``auto_advanced_view``) and the page's 设置
    (app/web/web_autonomy.py) list the same cards."""
    found = []
    for _, record in directory_store(state / "questions").query(chat_id=chat, status="answered", readonly=True):
        if not night_auto_advance.auto_answered(record):
            continue
        topic = str(record.get("topic_id") or "")
        if not topic or topic in off or not board_read.listed(topic, chat):
            continue
        raw = record.get("answered_at")  # Epoch seconds (core/store.py SETTLED_STAMPS); an ISO time in an older record.
        at = float(raw) if type(raw) in (int, float) else epoch_seconds(raw) or 0.0
        planned = night_auto_advance.plan(record) if not at else None
        at = float(planned["at"]) if planned is not None else at
        if since < at <= until:
            found.append((at, record))
    found.sort(key=lambda pair: pair[0], reverse=True)
    return found


def auto_advanced_view(state, chat, since, slot, read_jobs, *, off=frozenset()) -> list:
    """Topics whose question was auto-advanced (夜间托管 or 忙碌托管, ``mode``) in (since, slot], newest first."""
    by_id = {str(job.get("job_id")): job for job in read_jobs if job.get("job_id") is not None}
    by_msg = {str(job.get("message_id")): job for job in read_jobs if job.get("message_id")}
    rows = []
    for _, record in auto_answered_in(state, chat, since, slot, off=off):
        topic, token = str(record.get("topic_id") or ""), str(record.get("token") or "")
        cont = by_id.get(str(record.get("continuation_job_id") or ""))
        if cont is None:
            cont = by_msg.get("answer-" + token)
        settled = night_auto_advance.settled_state(record, str(cont.get("status") or "") if isinstance(cont, dict) else "")
        label, title = topic_label(state, topic)
        card = str(record.get("mirror_message_id") or "")
        if not card:
            card = str(record.get("question_message_id") or "")
        rows.append({"topic": topic, "label": label, "title": title, "pick": night_auto_advance.pick_summary(record),
                     "state": night_auto_advance.STATE_WORDS[settled], "tone": AUTO_TONES[settled], "card": card,
                     "mode": night_auto_advance.stamped_mode(night_auto_advance.plan(record)),
                     "when": night_auto_advance.when_words(night_auto_advance.plan(record))})
    return rows


MEMORY_RETIRED = "整理记忆不再提新约定，这个按钮已下线，没有改动任何记忆；只有「撤销」还在。"
KNOWLEDGE_SHOWN = 10  # Rows of 新记的知识; the rest is one line.
KNOWLEDGE_TEXT = 40  # Characters of an entry's text on its row.
KNOWLEDGE_OPS = {"add": "新增", "update": "改写", "drop": "作废"}


def knowledge_view(state, since, slot):
    """The 新记的知识 part (core/knowledge.py changes, COVEY_KNOWLEDGE=1): {"rows": [{op, id, where, text}],
    "more"} of the entries added, rewritten or dropped after ``since`` up to ``slot``, the newest first; {} when
    there are none (or the entries are off): the card then has no such part. It never makes a card be sent."""
    if not knowledge.enabled():
        return {}
    found = knowledge.changes(state, since, slot)
    rows = [{"op": KNOWLEDGE_OPS[change["op"]], "id": change["id"],
             "where": "通用" if change["scope"] == knowledge.OWNER else change["workspace"],
             "text": change["text"][:KNOWLEDGE_TEXT] + ("…" if len(change["text"]) > KNOWLEDGE_TEXT else "")}
            for change in found[:KNOWLEDGE_SHOWN]]
    return {"rows": rows, "more": len(found) - len(rows)} if rows else {}


def cleared(view, topics, at=None):
    """``view`` once 这些都不用回答了 took ``topics`` off (as of ``at``): their stale rows gone, their labels under
    ``cleared``, the rows themselves under ``cleared_rows`` and ``{topic: at}`` under ``cleared_taken`` (what 撤销 puts
    back: ``undone``); None when none of its stale rows is theirs (the card says so already)."""
    taken = [row for row in view.get("stale") or [] if row.get("topic") in topics]
    if not taken:
        return None
    out = {**view, "stale": [row for row in view.get("stale") or [] if row not in taken],
           "cleared": [*(view.get("cleared") or []), *(row.get("label") or "" for row in taken)]}
    if at is not None:
        out["cleared_rows"] = [*(view.get("cleared_rows") or []), *taken]
        out["cleared_taken"] = {**(view.get("cleared_taken") or {}), **{row["topic"]: at for row in taken}}
    return out


def undone(view, back, found):
    """``view`` once 撤销 put the topics ``back`` (a list) on the board: their lines gone from ``cleared``, and the ones
    still waiting (``found``: their topics, from core/board_read.py waits) among the stale rows again; one answered or
    retired since is not listed. None when the card has none of them under ``cleared_taken``."""
    taken = dict(view.get("cleared_taken") or {})
    if not any(topic in taken for topic in back):
        return None
    rows = [row for row in view.get("cleared_rows") or [] if row.get("topic") in back]
    labels = list(view.get("cleared") or [])
    for row in rows:
        if row.get("label") in labels:
            labels.remove(row.get("label"))
    out = {**view, "cleared": labels, "stale": [*(view.get("stale") or []), *(row for row in rows if row.get("topic") in found)],
           "cleared_rows": [row for row in view.get("cleared_rows") or [] if row.get("topic") not in back],
           "cleared_taken": {topic: at for topic, at in taken.items() if topic not in back}}
    for key in ("cleared", "cleared_rows", "cleared_taken"):
        if not out[key]:
            out.pop(key)
    return out


def taken_off(view, topics, at=None):
    """A 看板's ``view`` once ``topics`` were taken off (这些都不用回答了, or a stopped topic's 不管了): their stale rows
    under ``cleared`` and their blocks gone; None when none of them is on it."""
    on = any(row.get("topic") in topics for key in ("stale", "waiting", "running", "done") for row in view.get(key) or ())
    if not on:
        return None
    view = cleared(view, topics, at) or dict(view)
    return {**view, **{key: [row for row in view.get(key) or () if row.get("topic") not in topics]
                       for key in ("waiting", "running", "done")}}


class Digest:
    """``chat``: the chat it is sent to, '' the owner's private chat (Access.owner_chat); a personal group has one of
    its own (app/panels/group_boards.py), its record its own (app/panels/pins.py record_path) and
    ``name`` its thread's."""
    origin = ORIGIN  # What its card's 这些都不用回答了 says it is from (Overview.handed's key).

    def __init__(self, runtime, messenger, voice, *, chat="", name="digest") -> None:
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.fixed, self.name = chat, name
        self.others = {}  # chat_id -> a personal group's Digest (app/panels/group_boards.py): its 看板's clicks are its own.
        self.link = lambda ctx, chat, text, cards=None: linkify(text, ctx.state_dir, chat, profile=ctx.profile, cards=cards)
        self.menu = MenuPanel(self, BOARD_KIND, BOARD_FOLDER, BOARD_KIND)
        self.memory_tidy = None  # 整理记忆 (app/memory/memory_tidy.py MemoryTidy, COVEY_MEMORY on): the private chat's digest only.
        self.cleaning, self.cleaning_lock = set(), threading.Lock()  # Cards whose 清掉 is queued or running here.

    def menu_items(self):
        """The bot menu's 看板, always (app/unified.py menu)."""
        return {BOARD_KEY: self.board}

    def menu_folds(self):
        """A second 看板 on its card, the newest in the chat (app/panels/bot_menu.py)."""
        return {BOARD_KEY: self.fold_board}

    def board_view(self, ctx, chat, now=None):
        """看板's view now (``asked``): ``chat``'s digest.json only read. Feishu calls (the T links), so outside any
        lock."""
        now = time.time() if now is None else now
        last = read_object(record_path(ctx.state_dir, chat, RECORD)).get("last_slot")
        view = collect(ctx.state_dir, chat, now, board_since(self.times(ctx.state_dir), now, last), now, board=dismissable(), asked=True)
        # Each block of the 看板 opens its topic (cards/board.py): the topic's applink, read outside any lock.
        # A 等你 row's opens the card it is acted on (core/board_read.py waits): the question card, the launch card.
        # The old ones' labels link through their ``url`` (cards/overview.py stale_line), plain for the band to lead with.
        # All of them read at once (``urls``): one by one, eight topics whose cards were not kept took four seconds.
        self.link_rows(ctx, view)
        # ``at``: when it was read (a redraw from this view later says so, cards/board.py empty_state); ``first_use``: it
        # lists nothing and the chat never had a topic (还没有话题), told from a clear board.
        first = not any(view[key] for key in ("waiting", "stale", "running", "done")) and not board_read.has_topics(ctx.state_dir, chat)
        return {**view, "asked": True, "stamp": clock_words(now, now), "at": now, "can_dismiss": dismissable(),
                **({"first_use": True} if first else {}),
                "done_since": clock_words(view["since"], now) if view.get("since") else "",
                **self.where(chat), **self.tidy(ctx, chat), **web_view(),
                **self.projects_view(ctx, chat, view), **self.revisit_view(ctx, chat, now),
                **self.bg_view(ctx, chat, now)}

    def link_rows(self, ctx, view):
        """Each row of ``view``'s 等你, 在做, 做完 and old questions with the link that opens it (``url``): a 等我's the card it
        is acted on (core/board_read.py waits), a stopped one's and a running one's its task card (``card``), any other its
        topic at its newest card; all read at once (``urls``: one by one, eight topics whose cards were not kept took four
        seconds). A task waiting for 开始 says so on its button (``act``). Feishu reads: outside any lock."""
        rows = [row for key in ("waiting", "running", "done", "stale", "auto_advanced") for row in view.get(key) or ()]
        urls = self.urls(ctx, [(row.get("topic") or "", row.get("card") or "") for row in rows])
        for row in rows:
            row["url"] = urls.get((row.get("topic") or "", row.get("card") or ""), "")
            if row.get("kind") == "start":
                row["act"] = turn_words.START_ACT

    def revisit_view(self, ctx, chat, now):
        """到点回来看's rows on the 看板 (app/panels/revisits.py board_rows), each with its topic's link; {} without any (the switch
        off: the view is as before)."""
        rows = revisits.board_rows(ctx.state_dir, chat, lambda at: clock_words(at, now))
        if not rows:
            return {}
        urls = self.urls(ctx, [(row["topic"], "") for row in rows])
        for row in rows:
            row["url"] = urls.get((row["topic"], ""), "")
        return {"revisits": rows}

    def bg_view(self, ctx, chat, now):
        """长命令's rows on the 看板 (app/panels/bg_commands.py list_active), each topic with its link; {} without any."""
        grouped = bg_commands.list_active(ctx.state_dir, chat_id=chat, now=now)
        if not grouped:
            return {}
        rows = []
        for topic_id, views in grouped.items():
            label, title = topic_label(ctx.state_dir, topic_id)
            running = [view for view in views if view.item.state == bg.STATE_RUNNING]
            ended = [view for view in views if view.item.state != bg.STATE_RUNNING]
            earliest = min(view.item.started_at for view in (running or views))
            rows.append({
                "topic": topic_id,
                "label": label,
                "title": title,
                "count": len(running),
                "pending": len(ended),
                "since": clock_words(earliest, now),
                "started_at": earliest,
            })
        rows.sort(key=lambda row: row["started_at"])
        urls = self.urls(ctx, [(row["topic"], "") for row in rows])
        for row in rows:
            row["url"] = urls.get((row["topic"], ""), "")
            row.pop("started_at", None)
        return {"bg_commands": rows}

    def urls(self, ctx, pairs) -> dict:
        """{(topic, card): ``url``} for each pair with a topic, read in parallel (a Feishu read each when the link is
        not kept, app/topic_links.py) within topic_links.BUDGET seconds; one not read by then has ''. Outside any lock."""
        wanted = list(dict.fromkeys((topic, card) for topic, card in pairs if topic))
        if len(wanted) < 2:
            return {pair: self.url(ctx, *pair) for pair in wanted}
        pool = concurrent_futures.ThreadPoolExecutor(max_workers=min(LINK_READS, len(wanted)),
                                                     thread_name_prefix="board-link")
        try:
            reads = {pool.submit(self.url, ctx, *pair): pair for pair in wanted}
            done, _ = concurrent_futures.wait(reads, timeout=topic_links.BUDGET)
            return {reads[read]: read.result() for read in done if not read.exception()}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def url(self, ctx, topic, card="") -> str:
        try:
            return link_for(ctx.state_dir, topic, card=card, profile=getattr(ctx, "profile", None))
        except Exception:  # noqa: BLE001 - a block that opens nothing, as a topic without a link
            return ""

    def projects_view(self, ctx, chat, view):
        """The 看板's 专项 part (cards/board.py): each live project of ``chat`` with how its topics stand in ``view``,
        and (in the private chat) how many proposal cards wait (整理专项 on); nothing with 专项 off."""
        if not projects.enabled():
            return {}
        rows = {"waiting": {row.get("topic") for row in view.get("waiting") or ()},
                "running": {row.get("topic") for row in view.get("running") or () if not row.get("stuck")},
                "stuck": {row.get("topic") for row in view.get("running") or () if row.get("stuck")},
                "stopped": {row.get("topic") for row in view.get("done") or () if row.get("tone") == "stopped"}}
        found = []
        for record in projects.records(ctx.state_dir, chat):
            if record.get("state") not in (projects.ACTIVE, projects.PAUSED):
                continue
            topics = [topic for topic in (record.get("lead_topic_id"), *(record.get("threads") or ())) if topic]
            # Its own state when it is not at work (core/projects.py pause_tone): 停住了 and why for a guard's pause (继续 on
            # its block), 已停止 for the owner's stop, 收起 for one folded away.
            paused = projects.pause_tone(record)
            lead = record.get("lead_topic_id") or ""
            topic_set = set(topics)
            running_count = len(rows["running"] & topic_set)
            if (record.get("state") == projects.ACTIVE and not projects.folded(record)
                    and lead and lead in rows["waiting"] and lead not in rows["running"]):
                running_count += 1
            found.append({"id": str(record.get("id") or ""), "name": record.get("name") or "",
                          "goal": record.get("goal") or "", "topics": topics,
                          "waiting": len(rows["waiting"] & topic_set),
                          "stopped": len(rows["stopped"] & topic_set),
                          "stuck": len(rows["stuck"] & topic_set),
                          "running": running_count,
                          "lead": lead, "_card": projects.card_message(record),
                          **({"folded": True} if paused == "idle" else
                             {"halted": projects.stop_reason(record) or True} if paused == "stopped" else
                             {"cancelled": True} if paused == "cancelled" else {}),
                          "_at": float(record.get("updated_at") or 0)})
        # What asks for him first (等你, the project's own 停住了, its topics' 停住了 and 可能卡住), then the ones at work, then
        # the rest, each the most recently changed first; folded away last (cards/board.py puts those and what is past its
        # SHOWN blocks in one fold).
        found.sort(key=lambda entry: (bool(entry.get("folded")), not entry["waiting"], not entry.get("halted"),
                                      not entry["stopped"], not entry["stuck"], not entry["running"], -entry["_at"]))
        for entry in found:
            entry.pop("_at")
        # The proposals waiting for him, each with its topics, to decide right on the 看板 (under 等你), not by scrolling up
        # the chat.
        pending = self.pending(ctx, chat)
        if self.where(chat) and not found:
            return {}
        urls = self.urls(ctx, [(entry["lead"], entry["_card"]) for entry in found]
                         + [(row["topic"], "") for entry in pending for row in entry["rows"]])
        for entry in found:
            entry["url"] = urls.get((entry.pop("lead"), entry.pop("_card")), "")
        for entry in pending:
            for row in entry["rows"]:
                row["url"] = urls.get((row["topic"], ""), "")
        return {"projects": found, "proposals": len(pending), "pending": pending}

    def pending(self, ctx, chat) -> list:
        """The proposals of 整理专项 waiting for the owner's 好 (core/board_read.py waiting_proposals: 要你处理 counts them, as
        projects_list and 整理专项's 还在等你定 list them), each {id, name, goal, why, rows: its topics {topic, label, title}};
        [] in a group (整理专项 sorts the private chat's topics) and with 整理专项 off."""
        if self.where(chat):
            return []
        found = []
        for record in board_read.waiting_proposals(ctx.state_dir).values():
            rows = []
            for topic in dict.fromkeys(record.get("topics") or ()):
                label, title = label_title(ctx.state_dir, topic)
                rows.append({"topic": topic, "label": label, "title": title})
            found.append({"id": record["id"], "name": record.get("name") or "", "goal": record.get("goal") or "",
                          "why": record.get("why") or "", "rows": rows})
        return found

    def asks_view(self, ctx, chat):
        """What 要你处理 counts beyond the topics, for the 早晚汇总 (the 看板 has them in its 专项 part): the projects a guard
        paused (``projects``, each {id, name, halted, url}: cards/board.py halted) and the proposals waiting (``pending``,
        each topic with its link); {} for none. A project here names no topics: the 早晚汇总 lists its topics as any others."""
        halted = [
            {"id": key, "name": record.get("name") or "", "goal": "", "topics": [], "lead": record.get("lead_topic_id") or "",
             "_card": projects.card_message(record), "halted": projects.stop_reason(record) or True}
            for key, record in board_read.halted_projects(ctx.state_dir, chat).items()]
        pending = self.pending(ctx, chat)
        urls = self.urls(ctx, [(entry["lead"], entry["_card"]) for entry in halted if entry["lead"]]
                         + [(row["topic"], "") for entry in pending for row in entry["rows"]])
        for entry in halted:
            entry["url"] = urls.get((entry.pop("lead"), entry.pop("_card")), "")
        for entry in pending:
            for row in entry["rows"]:
                row["url"] = urls.get((row["topic"], ""), "")
        return {**({"projects": halted} if halted else {}), **({"pending": pending} if pending else {})}

    def progress_view(self, ctx, chat, now):
        """话题优先 on (core/topic_first.py): the 早晚汇总's 专项 part (cards/digest.py progress_part), each project of ``chat``
        at work with its 进度一行 (app/project/project_facts.py progress_line) and the link that opens its card (``urls``, as the
        看板's 专项 part has it), 等你 → 停住了 → 可能卡住 → 在做 (project_facts.PROGRESS_RANK), each the most recently changed first.
        A project paused (a guard's pause is a row of 停住了 already, ``asks_view``; the owner's stop, folded away) or done is not
        in it, nor one whose records cannot be read (a log line). {} with the switch off, with 专项 off or none at
        work: the view is then as before. It never makes a card be sent. ``progress_rework``, with any: how often this week
        (本周, as 本周找你 counts it) a lead of ``chat``'s projects, at work or not, handed a topic the same work again (core/
        project_checklist.py reworks), for the part's line under its rows."""
        if not projects.enabled() or not topic_first.enabled():
            return {}
        found, reworked = [], 0
        for record in projects.records(ctx.state_dir, chat):
            try:
                reworked += len(project_checklist.reworks(ctx.state_dir, str(record.get("id") or ""),
                                                          since=now - weekly_usage.WINDOW_DAYS * 86400))
            except (OSError, ValueError) as exc:  # The digest goes out without that project's reworks.
                self.runtime.log(f"digest rework log unreadable project={str(record.get('id') or '')[-6:]}: {type(exc).__name__}")
            if projects.state_of(record) != projects.ACTIVE:
                continue
            try:
                line = project_facts.progress_line(ctx.state_dir, record, now)
            except Exception as exc:  # noqa: BLE001 - the digest goes out without that project's line
                self.runtime.log(f"digest progress unreadable project={str(record.get('id') or '')[-6:]}: {type(exc).__name__}")
                continue
            if line:
                found.append({"id": str(record.get("id") or ""), "name": str(record.get("name") or ""), **line,
                              "_lead": str(record.get("lead_topic_id") or ""), "_card": projects.card_message(record),
                              "_at": float(record.get("updated_at") or 0)})
        found.sort(key=lambda entry: (project_facts.PROGRESS_RANK.get(entry["state"], len(project_facts.PROGRESS_RANK)),
                                      -entry["_at"]))
        urls = self.urls(ctx, [(entry["_lead"], entry["_card"]) for entry in found if entry["_lead"]])
        for entry in found:
            entry.pop("_at")
            entry["url"] = urls.get((entry.pop("_lead"), entry.pop("_card")), "")
        if not found:
            return {}
        return {"progress": found, **({"progress_rework": reworked} if reworked else {})}

    def tidy(self, ctx, chat):
        """The 专项 part (cards/project_proposal.py board_rows): with 整理专项 on, in the owner's private chat (a group's
        看板 has none: 整理专项 sorts the private chat's topics)."""
        if not project_proposals.enabled() or self.where(chat):
            return {}
        return {"tidy": {}}

    def where(self, chat):
        """The card's word for ``chat`` when it is a group with a butler (cards/digest.py), else nothing."""
        return {"where": "群"} if chat in getattr(self.runtime.access, "agent_groups", ()) else {}

    def path(self, ctx):
        return record_path(ctx.state_dir, self.fixed, RECORD)

    def board(self, ctx, chat_id, source, shown=None):
        """The bot menu's 看板: a new card in ``chat_id`` (the owner's private chat) for the click ``source``."""
        self.menu.open(ctx, chat_id, source, lambda token, record: board_card(record["digest"]), BOARD_FAILED,
                       fields=lambda: {"digest": self.board_view(ctx, chat_id)}, shown=shown)
        self.runtime.log(f"digest board sent event={source[-10:]}")

    def fold_board(self, ctx, chat_id, source, message_id):
        """看板 again on its card, the newest in the chat: folded, or unfolded with a fresh view (MenuPanel toggle)."""
        return self.menu.toggle(ctx, chat_id, source, message_id, lambda token, record: board_card(record["digest"]),
                                lambda token, record: folded_board(),
                                fields=lambda: {"digest": self.board_view(ctx, chat_id)})

    @staticmethod
    def matches(raw):
        return isinstance(raw, dict) and (raw.get("kind") in BOARD_KINDS or raw.get("kind") in (MEMORY_KIND, WORKTREE_KIND))

    def claim(self, ctx, event, raw, owner):
        """刷新, 记为看过 or a project's 继续 on a 看板 card, or 去看板 under an answered question (cards/board.py KINDS;
        app/unified.py PANELS), else None: the owner's only; the card redrawn from a fresh view once the click is
        acknowledged, or the 看板 sent."""
        if not self.matches(raw):
            return None
        kind = raw["kind"]
        other = self.others.get(str(event.get("chat_id") or ""))
        if other is not None:
            return other.claim(ctx, event, raw, owner)
        if not owner:
            return "owner_only"
        if kind == MEMORY_KIND:
            return self.memory_click(ctx, event, raw)
        if kind == WORKTREE_KIND:
            return self.worktree_click(ctx, event)
        message = str(event.get("message_id") or "")
        if kind == OPEN_KIND:
            # 去看板 under an answered question: the bot menu's 看板, a new card for this click (its event id keys it).
            chat, source = str(event.get("chat_id") or ""), str(event.get("event_id") or "")
            if not source or not chat or chat != (self.fixed or self.runtime.access.notify_chat()):
                return "board_open_ignored"
            after_ack(lambda: self.board(ctx, chat, source))
            return "board_open"
        if kind in RETIRED_KINDS:
            # 记为看过, 取消, 继续 and 检查并继续 were taken off the rows (T898): said in words, nothing done, the card redrawn.
            chat_id, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or message)
            after_ack(lambda: self.retired_click(ctx, kind, chat_id, event_id, message))
            return "board_retired"
        if message:
            after_ack(lambda: self.board_refresh(ctx, message))
        return "board_refresh"

    def retired_click(self, ctx, kind, chat_id, event_id, message):
        """A click on a small button an older 看板 card still has (cards/board.py RETIRED_KINDS), after the acknowledgement:
        what replaces it said in the chat (app/card_actions.py RETIRED_TEXT), then the card redrawn from a fresh view."""
        from covey.app.card_actions import RETIRED_TEXT
        text = RETIRED_TEXT.get(kind)
        if text and chat_id:
            self.messenger.reply(ctx, chat_id, text, self.voice.key("retired-button", event_id), voice=self.voice)
        if message:
            self.board_refresh(ctx, message)

    def memory_click(self, ctx, event, raw):
        """撤销 on the evening digest's 整理记忆 (the owner's): decided (app/memory/memory_tidy.py ``decide``) and the card redrawn once
        acknowledged. An older card's 确认长期 or 不对 (retired) is answered in words and decides nothing."""
        run, op, message = raw.get("run"), raw.get("op"), str(event.get("message_id") or "")
        if (self.memory_tidy is None or not (isinstance(run, str) and re.fullmatch(r"t[0-9a-f]{8}", run))
                or not message):
            return "digest_memory_ignored"
        if op != "undo":  # 确认长期 and 不对 are gone: say so, decide nothing (new rules are no longer made here).
            chat_id, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or message)
            if chat_id:
                after_ack(lambda: self.messenger.reply(ctx, chat_id, MEMORY_RETIRED, self.voice.key("retired-button", event_id),
                                                       voice=self.voice))
            return "digest_memory_retired"
        after_ack(lambda: self.memory_decided(ctx, message, run, op))
        return "digest_memory"

    def memory_decided(self, ctx, message_id, run_id, op):
        """After a click on 整理记忆: the run decided, then the card ``message_id`` redrawn from its saved view with the run as it
        stands now. A card whose view is no longer kept is left as it is."""
        from covey.app.memory.memory_tidy import view_of
        run = self.memory_tidy.decide(ctx, run_id, op)
        if run is None:
            self.runtime.log(f"digest memory {op} run={run_id}: no such run")
            return
        path = self.path(ctx)
        with resource_lock("digest", str(path)):
            sent = read_object(path).get("sent")
        entry_view = sent.get(message_id) if isinstance(sent, dict) else None
        view = entry_view.get("view") if isinstance(entry_view, dict) else None
        if not isinstance(view, dict) or not view.get("memory_tidy"):
            self.runtime.log(f"digest card not redrawn message={message_id[-8:]}: no view of its 整理记忆 kept")
            return
        view = {**view, "memory_tidy": view_of(run) or view["memory_tidy"]}
        if not deliver_card(self.messenger, CardWriteOp.PATCH, ctx.profile,
                            message_id=message_id, card=digest_card(view)).ok:
            self.runtime.log(f"digest card redraw failed message={message_id[-8:]}")
            return
        with resource_lock("digest", str(path)):
            record = read_object(path)
            sent = record.get("sent") if isinstance(record.get("sent"), dict) else {}
            if isinstance(sent.get(message_id), dict):
                write_json(path, {**record, "sent": {**sent, message_id: {**sent[message_id], "view": view}}},
                           ensure_ascii=False)

    def worktree_click(self, ctx, event):
        """清掉 on the evening digest's 话题 worktree (the owner's): the worktrees cleaned once acknowledged (``worktrees_cleaned``).
        Clicked again while that is queued or runs (here, or marked ``cleaning`` less than CLEAN_STALE ago): one line under the
        card says so (CLEANING), after the acknowledgement, and nothing more is cleaned."""
        message = str(event.get("message_id") or "")
        if not message:
            return "digest_worktrees_ignored"
        with self.cleaning_lock:
            busy = message in self.cleaning
            if not busy:
                self.cleaning.add(message)
        if busy or self.marked_cleaning(ctx, message):
            if not busy:
                with self.cleaning_lock:
                    self.cleaning.discard(message)
            chat, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or message)
            after_ack(lambda: self.messenger.send_message(ctx.profile, chat, CLEANING,
                                                          self.voice.key("digest-cleaning", event_id),
                                                          reply_to_message_id=message, voice=self.voice))
            return "digest_worktrees_busy"

        def clean():
            try:
                self.worktrees_cleaned(ctx, message)
            finally:
                with self.cleaning_lock:
                    self.cleaning.discard(message)
        after_ack(clean)
        return "digest_worktrees"

    def marked_cleaning(self, ctx, message_id, now=None) -> bool:
        """Whether the saved view of the card ``message_id`` says its 清掉 is under way (``cleaning`` less than CLEAN_STALE
        ago, not ``done``): a process before a restart left it so. Read only."""
        now = time.time() if now is None else now
        sent = read_object(self.path(ctx)).get("sent")
        entry = sent.get(message_id) if isinstance(sent, dict) and isinstance(sent.get(message_id), dict) else {}
        view = entry.get("view") if isinstance(entry.get("view"), dict) else {}
        part = view.get("worktrees") if isinstance(view.get("worktrees"), dict) else {}
        try:
            return not part.get("done") and now - float(part.get("cleaning") or 0) < CLEAN_STALE
        except (TypeError, ValueError):
            return False

    def worktrees_cleaned(self, ctx, message_id, now=None):
        """After 清掉: of the worktrees the card ``message_id`` listed, each that still may go (``still_prunable``) removed without
        --force (app/worktrees.py remove_worktree: one with changes or untracked files stays; its branch is not touched), then
        the card redrawn from its saved view with what was done (``done``: removed, kept, gone). A card already cleaned or being
        cleaned (``cleaning``, CLEAN_STALE), or whose view is no longer kept, is left as it is. git runs outside the lock (rule 1)."""
        now = time.time() if now is None else now
        path = self.path(ctx)
        claimed = {}

        def claim(record):
            """The card's 话题 worktree marked ``cleaning`` (``claimed["part"]``), unless it is gone, done or being cleaned."""
            sent = record.get("sent") if isinstance(record.get("sent"), dict) else {}
            entry = sent.get(message_id) if isinstance(sent.get(message_id), dict) else {}
            view = entry.get("view") if isinstance(entry.get("view"), dict) else {}
            part = view.get("worktrees") if isinstance(view.get("worktrees"), dict) else None
            busy = part is not None and now - float(part.get("cleaning") or 0) < CLEAN_STALE
            claimed["why"] = "no view of them kept" if part is None else "already cleaned" if part.get("done") else \
                "being cleaned" if busy else ""
            if claimed["why"]:
                return record
            claimed["part"] = {**part, "cleaning": now}
            return {**record, "sent": {**sent, message_id: {**entry, "view": {**view, "worktrees": claimed["part"]}}}}

        try:
            with resource_lock("digest", str(path)):
                update_json(path, claim, ensure_ascii=False)
        except Unreadable:
            claimed["why"] = "digest.json unreadable"
        if "part" not in claimed:
            self.runtime.log(f"digest worktrees not cleaned message={message_id[-8:]}: {claimed.get('why')}")
            return
        part = claimed["part"]
        removed = kept = gone = 0
        root = worktrees.worktree_root()  # The 网页「工作空间」's root, the one worktrees_view scanned.
        for tail in dict.fromkeys(str(each) for each in part.get("paths") or () if isinstance(each, str)):
            if not still_prunable(ctx.state_dir, tail, now):
                gone += 1
                continue
            why = remove_worktree(worktree_target(root, tail))
            if why:
                kept += 1
                self.runtime.log(f"digest worktree kept {tail[-60:]}: {why[:120]}")
            else:
                removed += 1
        part = {**{key: value for key, value in part.items() if key != "cleaning"},
                "done": {"removed": removed, "kept": kept, "gone": gone, "at": now}}
        drawn = {}

        def settle(record):
            """The card's view with what 清掉 did (``drawn["view"]``); a card no longer kept is not written back."""
            sent = record.get("sent") if isinstance(record.get("sent"), dict) else {}
            entry = sent.get(message_id) if isinstance(sent.get(message_id), dict) else None
            if entry is None or not isinstance(entry.get("view"), dict):
                return record
            drawn["view"] = {**entry["view"], "worktrees": part}
            return {**record, "sent": {**sent, message_id: {**entry, "view": drawn["view"]}}}

        try:
            with resource_lock("digest", str(path)):
                update_json(path, settle, ensure_ascii=False)
        except Unreadable:
            pass
        view = drawn.get("view")
        self.runtime.log(f"digest worktrees cleaned message={message_id[-8:]} removed={removed} kept={kept} gone={gone}")
        if view is None:
            self.runtime.log(f"digest card not redrawn message={message_id[-8:]}: no view of it kept")
        elif not deliver_card(self.messenger, CardWriteOp.PATCH, ctx.profile,
                              message_id=message_id, card=digest_card(view)).ok:
            self.runtime.log(f"digest card redraw failed message={message_id[-8:]}")

    def daily(self, ctx, chat, slot, now) -> dict:
        """The evening digest's own parts (the private chat's, the day's last time): 本周找你, 今天代答, 整理记忆 and 话题 worktree; each
        one that cannot be read is left out (a log line)."""
        found = {}
        try:
            found["reached"] = weekly_usage.reached(ctx.state_dir, now, log=self.runtime.log)
        except Exception as exc:  # noqa: BLE001 - the digest goes out without it
            self.runtime.log(f"digest reached unreadable: {type(exc).__name__}")
        try:
            proxied = proxy_view(ctx.state_dir, now)
        except Exception as exc:  # noqa: BLE001
            self.runtime.log(f"digest proxy count unreadable: {type(exc).__name__}")
            proxied = {}
        if proxied:
            found["proxy"] = proxied
        if self.memory_tidy is not None and memory.enabled():
            tidied = self.memory_tidy.view(ctx, chat, slot, now)  # 整理记忆, the day's run: never raises.
            if tidied:
                found["memory_tidy"] = tidied
        found.update(worktrees_view(ctx.state_dir, now, self.runtime.log))  # 话题 worktree: never raises.
        return found

    def board_refresh(self, ctx, message_id, notice=""):
        """A 看板 card redrawn from a fresh view, after a proposal on it was decided (app/project/project_tidy.py ``handed``),
        its 刷新 was clicked or a retired button of it (``claim``; ``notice``: one line under the band of this redraw alone). Whether ``message_id`` is a 看板 card."""
        chat = self.fixed or self.runtime.access.notify_chat()
        folder = self.menu.directory(ctx)
        try:
            paths = sorted(folder.glob("*.json"), key=lambda path: path.stat().st_mtime)[-BOARD_SCANNED:]
        except OSError:
            return False
        for path in reversed(paths):
            if read_object(path).get("message_id") != message_id or not chat:
                continue
            view = self.board_view(ctx, chat)  # Feishu reads for the links: outside the lock.
            with self.menu.lock(path):
                record = read_object(path)
                if record.get("message_id") != message_id or not isinstance((record.get("view") or {}).get("revision"), int):
                    return True
                changed = {**record, "digest": view, "view": {**record["view"], "revision": record["view"]["revision"] + 1}}
                confirmed = settle(ctx, path, record, changed, board_card(view, notice=notice), self.messenger, BOARD_KIND)
            self.runtime.log(f"digest board refreshed message={message_id[-8:]} confirmed={bool(confirmed)}")
            return True
        return False

    def board_dismissed(self, ctx, message_id, topics, at=None):
        """``dismissed`` on a 看板 card: its record's view redrawn with those topics taken off; whether it was one."""
        folder = self.menu.directory(ctx)
        try:
            paths = sorted(folder.glob("*.json"), key=lambda path: path.stat().st_mtime)[-BOARD_SCANNED:]
        except OSError:
            return False
        for path in reversed(paths):
            if read_object(path).get("message_id") != message_id:
                continue
            with self.menu.lock(path):
                record = read_object(path)
                view = taken_off(record.get("digest"), set(topics), at) if isinstance(record.get("digest"), dict) else None
                if view is None or record.get("message_id") != message_id or not isinstance(
                        (record.get("view") or {}).get("revision"), int):
                    return True
                changed = {**record, "digest": view, "view": {**record["view"], "revision": record["view"]["revision"] + 1}}
                confirmed = settle(ctx, path, record, changed, board_card(view, time.time()), self.messenger, BOARD_KIND)
            self.runtime.log(f"digest board redrawn message={message_id[-8:]} confirmed={confirmed}")
            return True
        return False

    def times(self, state_dir=None):
        return configured(self.runtime.log, state_dir=state_dir)

    def threads(self):
        """Its worker, always started so web settings changes take effect without a restart (app/unified.py worker_targets)."""
        return ((self.name, lambda ctx: every(self.runtime, TICK, self.tick, args=(ctx,), isolate="digest")),)

    def save(self, ctx, **fields):
        path = self.path(ctx)
        with resource_lock("digest", str(path)):
            saved = read_object(path)
            write_json(path, {**saved, "schema_version": 1, **fields}, ensure_ascii=False)

    def tick(self, ctx, times=None, now=None):
        now = time.time() if now is None else now
        if times is None:
            times = self.times(ctx.state_dir)
        if not times:
            return
        record = read_object(self.path(ctx))
        last = record.get("last_slot")
        slot = due(times, now, last)
        if slot is None:
            return
        pending = record.get("pending") if isinstance(record.get("pending"), dict) else {}
        if pending.get("slot") == slot:
            if now - float(pending.get("tried_at") or 0) >= RETRY:
                self.send(ctx, slot, pending, now)
            return
        chat = self.fixed or self.runtime.access.notify_chat()
        if not chat:
            return  # No private chat with the owner known yet: tried again until the time is CATCH_UP old.
        # 要你处理 as the 看板 and 手上的事 count it (``asked``: what stopped however long ago, what may be stuck, the projects a
        # guard paused, the proposals waiting); 整理专项's button is the 看板's alone.
        view = {**collect(ctx.state_dir, chat, slot, since_of(times, slot, last), now, board=dismissable(), asked=True),
                **self.where(chat), **web_view()}
        view.update(self.asks_view(ctx, chat))
        view.update(self.progress_view(ctx, chat, now))  # 话题优先's 专项 part ({} off).
        if not self.fixed:
            view.update(review_view(ctx.state_dir, self.runtime.log))
        if not self.fixed and last_of_day(times, slot):
            view.update(self.daily(ctx, chat, slot, now))
        waits = bool(view.get("memory_tidy"))  # 整理记忆 put something away: it says so, with 撤销.
        has_items = any(bool(view.get(key)) for key in ("waiting", "stale", "running", "done", "pending", "projects", "auto_advanced"))
        if not (has_items or waits):
            self.save(ctx, last_slot=slot, pending=None)
            self.runtime.log("digest not sent: nothing to list")
            return
        self.link_rows(ctx, view)
        named = f"{self.fixed}-{int(slot)}" if self.fixed else str(int(slot))  # A group's send is its own.
        pending = {"slot": slot, "chat_id": chat, "key": self.voice.safe_key(self.voice.key("digest", named)),
                   "view": view, "card": digest_card(view), "text": digest_text(view), "tries": 0, "tried_at": 0}
        self.save(ctx, pending=pending)
        self.send(ctx, slot, pending, now)

    def send(self, ctx, slot, pending, now):
        from covey.app.channels.plain_presenter import deliver_system_notice
        from covey.core import placement

        view = pending.get("view") if isinstance(pending.get("view"), dict) else {}
        has_action = (
            any(isinstance(row, dict) and row.get("state") == "open" for row in (view.get("remember") or ()))
            or bool((view.get("worktrees") or {}).get("cleanable"))
        )
        if placement.feishu_quiet(ctx.state_dir) and not has_action:
            self.save(ctx, last_slot=slot, pending=None)
            self.runtime.log("digest suppressed by feishu_quiet")
            return
        pending = {**pending, "tries": int(pending.get("tries") or 0) + 1, "tried_at": now}
        self.save(ctx, pending=pending)  # The try counts even if the process ends during it.
        cards = []
        channel_used, plain_ok = deliver_system_notice(
            self.runtime, f"digest:{pending['key']}", pending["text"], pending["key"], preferred=("feishu",),
        )
        if channel_used == "deduped":
            sent_ok = True
        elif channel_used == "feishu":
            sent_ok = bool(self.messenger.send_message(
                ctx.profile, pending["chat_id"], pending["text"], pending["key"],
                voice=self.voice, card=pending["card"], on_card=cards.append,
            ))
        elif channel_used == "none":
            sent_ok = False
        else:
            sent_ok = plain_ok
        if sent_ok:
            message = cards[0] if cards else ""
            self.save(ctx, last_slot=slot, sent_at=time.time(), message_id=message, pending=None,
                      sent=self.kept(ctx, message, slot, pending.get("view")))
            self.runtime.log(f"digest sent slot={time.strftime('%H:%M', time.localtime(slot))} "
                             f"card={'yes' if cards else 'no'}")
        elif pending["tries"] >= SEND_TRIES:
            self.save(ctx, last_slot=slot, pending=None)
            self.runtime.log(f"digest not sent after {pending['tries']} tries; given up")
        else:
            self.runtime.log(f"digest not sent try={pending['tries']}; tried again in {RETRY} s")

    def kept(self, ctx, message, slot, view):
        """The record's ``sent`` with this card's view, the last SENT_KEPT cards' (no view: an older pending's)."""
        sent = read_object(self.path(ctx)).get("sent")
        sent = {key: value for key, value in sent.items() if isinstance(value, dict)} if isinstance(sent, dict) else {}
        if message and isinstance(view, dict):
            sent[message] = {"slot": slot, "view": view}
        return dict(sorted(sent.items(), key=lambda item: float(item[1].get("slot") or 0))[-SENT_KEPT:])

    def dismissed(self, ctx, message_id, topics, at=None):
        """After a click on this card's 这些都不用回答了 (Overview.handed, once acknowledged): the card redrawn
        from its saved view with that line grey, 已撤下 N 个, no button; the view saved once Feishu took it. A card
        without a saved view (sent before they were, or no longer kept) is left as it is."""
        path = self.path(ctx)
        with resource_lock("digest", str(path)):
            sent = read_object(path).get("sent")
        entry = sent.get(message_id) if isinstance(sent, dict) else None
        view = entry.get("view") if isinstance(entry, dict) else None
        if entry is None and self.board_dismissed(ctx, message_id, topics, at):
            return
        view = cleared(view, set(topics), at) if isinstance(view, dict) else None
        if view is None:
            self.runtime.log(f"digest card not redrawn message={message_id[-8:]}: no view of those topics kept")
            return
        if not deliver_card(self.messenger, CardWriteOp.PATCH, ctx.profile,
                            message_id=message_id, card=digest_card(view)).ok:
            self.runtime.log(f"digest card redraw failed message={message_id[-8:]}")
            return
        with resource_lock("digest", str(path)):
            record = read_object(path)
            sent = record.get("sent") if isinstance(record.get("sent"), dict) else {}
            if isinstance(sent.get(message_id), dict):
                write_json(path, {**record, "sent": {**sent, message_id: {**sent[message_id], "view": view}}},
                           ensure_ascii=False)
        self.runtime.log(f"digest card redrawn message={message_id[-8:]} cleared={len(view['cleared'])}")

    def undismissed(self, ctx, message_id, back):
        """After a click on 撤销 under this card's 已撤下 line (Overview.unhanded, once acknowledged; ``back``: the
        topics put back): a 看板 card is redrawn from a fresh view, which lists what waits now; the timed card from its
        saved view with the topics that still wait among the old questions again (one answered or retired since is
        not listed, and the line goes), and that view saved once Feishu took it."""
        if self.board_refresh(ctx, message_id):
            return
        path = self.path(ctx)
        with resource_lock("digest", str(path)):
            sent = read_object(path).get("sent")
        entry = sent.get(message_id) if isinstance(sent, dict) else None
        view = entry.get("view") if isinstance(entry, dict) else None
        chat = self.fixed or self.runtime.access.notify_chat()
        if not isinstance(view, dict) or not chat:
            self.runtime.log(f"digest card not redrawn message={message_id[-8:]}: no view kept")
            return
        now = time.time()
        waiting = {wait.topic for wait in board_read.waits(ctx.state_dir, chat, now, off=taken_off_now(ctx.state_dir, chat, now)).all}
        view = undone(view, set(back), waiting)
        if view is None:
            self.runtime.log(f"digest card not redrawn message={message_id[-8:]}: none of those topics on it")
            return
        if not deliver_card(self.messenger, CardWriteOp.PATCH, ctx.profile,
                            message_id=message_id, card=digest_card(view)).ok:
            self.runtime.log(f"digest card redraw failed message={message_id[-8:]}")
            return
        with resource_lock("digest", str(path)):
            record = read_object(path)
            sent = record.get("sent") if isinstance(record.get("sent"), dict) else {}
            if isinstance(sent.get(message_id), dict):
                write_json(path, {**record, "sent": {**sent, message_id: {**sent[message_id], "view": view}}},
                           ensure_ascii=False)
        self.runtime.log(f"digest card redrawn message={message_id[-8:]} put back={len(back)}")
