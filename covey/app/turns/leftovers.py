"""After a turn's backend has closed, the processes its commands left running (core/task_processes.py): the
search tools are ended, the rest are named on the task card for the user, as a line of the Bridge's own."""
from __future__ import annotations

import datetime as _dt
import time
from pathlib import Path

from covey.core import bg, env as cenv
from covey.cards.trace_view import BRIDGE_NOTE
from covey.core.task_processes import TASK_DIR_ENV, stop_leftovers

SHOWN = 5
BG_HINT = "要跑完叫醒，用 covey bg start。"


def _listing(items) -> str:
    shown = [f"{item.name}（PID {item.pid}，{item.rss / 2 ** 30:.1f} GiB）{item.command}" for item in items[:SHOWN]]
    return "；".join(shown) + (f"；等共 {len(items)} 个" if len(items) > SHOWN else "")


def leftover_note(stopped, running, at: str, *, bg_running: int = 0) -> str:
    """The card's line for ``stopped`` search tools, other processes still ``running``, and active 长命令."""
    lines = []
    if stopped:
        pending = sum(1 for item in stopped if item.outcome != "stopped")
        lines.append(f"机器人 {at} 结束了本轮命令留下的 {len(stopped)} 个搜索进程：{_listing(stopped)}"
                     + (f"。其中 {pending} 个还没退出，可能卡在 NAS 读写上" if pending else "") + "。")
    if running:
        lines.append(("" if lines else f"机器人 {at} 检查：")
                     + f"本轮命令留下的 {len(running)} 个进程仍在运行，没有处理：{_listing(running)}。{BG_HINT}")
    if bg_running > 0:
        lines.append(("" if lines else f"机器人 {at} 检查：")
                     + f"本轮起了 {bg_running} 条长命令在跑，结束时会叫醒这个话题。")
    return "\n".join(lines)


def stop_task_leftovers(runtime, interaction, ctx, job) -> None:
    """Only in a task runner, which marks its commands (app/turns/runner.py): a job the Bridge runs in its own process
    (an app built without arguments, in tests) has no marker. Never the turn's failure."""
    run_dir = cenv.get(TASK_DIR_ENV)
    if not run_dir:
        return
    run_path = Path(run_dir)
    try:
        active_bg = bg.active_turn_commands(run_path)
        bg_sessions = bg.managed_sessions(active_bg)
        bg_watched = bg.watched_pids(active_bg)
        stopped, running = stop_leftovers(run_path, skip_sessions=bg_sessions, skip_pids=bg_watched)
    except Exception as exc:  # noqa: BLE001 - a check after the turn; its text may name paths
        runtime.log(f"task leftovers not checked: {type(exc).__name__}")
        return
    bg_count = len(active_bg)
    if not stopped and not running and not bg_count:
        return
    bg_part = f" bg={bg_count}" if bg_count else ""
    runtime.log(f"task leftovers job=#{job.job_id} stopped={sum(item.outcome == 'stopped' for item in stopped)} "
                f"pending={sum(item.outcome != 'stopped' for item in stopped)} running={len(running)}{bg_part} "
                f"pids={','.join(str(item.pid) for item in [*stopped, *running][:20])}")
    if job.tool_trace is None:
        return
    at = _dt.datetime.now().astimezone().strftime("%H:%M")
    try:
        interaction.structured_harness_event(ctx, job, "progress_note", {
            "id": f"bridge-leftovers-{time.time_ns()}", "title": BRIDGE_NOTE,
            "text": leftover_note(stopped, running, at, bg_running=bg_count)}, None, from_backend=False)
    except Exception as exc:  # noqa: BLE001 - the processes are handled; only the card line failed
        runtime.log(f"task leftovers not shown: {type(exc).__name__}")
