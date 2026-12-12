"""Single-turn runaway loop guard across Harnesses: stops rapid compaction storms or repeated identical failed steps.

Built-in thresholds only (no extra environment switches):
- ``COMPACT_BURST_COUNT`` completed main-task auto-compactions within ``COMPACT_BURST_WINDOW`` seconds.
- ``COMPACT_TURN_LIMIT`` total completed main-task auto-compactions in a single turn.
- ``FAILED_STEP_STREAK`` consecutive identical failed main-task steps (with a concrete detail).
"""
from __future__ import annotations

import time
from typing import Any

from covey.core.protocol import STEP_ENDED, STEP_TITLES
from covey.core.result import STATUS_MESSAGES

# Built-in conservative thresholds calibrated against real 7-day traces (no false positives on long polling turns):
# - 6 compactions in 15 min catches low-threshold compaction storms within ~10 min instead of running for hours.
# - 15 compactions in one turn caps slow compaction loops even when each turn takes several minutes.
# - 12 identical consecutive failed steps catches non-compaction stuck tool failure loops without hurting normal retries.
COMPACT_BURST_COUNT = 6
COMPACT_BURST_WINDOW = 15 * 60
COMPACT_TURN_LIMIT = 15
FAILED_STEP_STREAK = 12
PRE_TURN_COMPACT_ID = "compact-before-turn"
LOOP_STATUS = STATUS_MESSAGES["runaway_loop"]


def _step_signature(name: str, detail: Any) -> tuple[str, str] | None:
    text = " ".join(str(detail or "").split())
    title = STEP_TITLES.get(name, name)
    if not text or text == title or text == name:
        return None
    return title, text


class LoopGuard:
    """Per-turn runaway detector fed with main-task ``tool`` events."""

    def __init__(self) -> None:
        self.compactions: list[float] = []
        self.seen_compactions: set[str] = set()
        self.seen_failed: set[str] = set()
        self.failed_key: tuple[str, str] | None = None
        self.failed_streak: int = 0
        self.tripped: dict[str, Any] | None = None

    def observe(self, data: dict[str, Any], now: float | None = None) -> dict[str, Any] | None:
        """Inspect one main-task ``tool`` event. Returns the stop verdict dict once when a limit trips, else None."""
        if self.tripped is not None or not isinstance(data, dict):
            return None
        status = data.get("status")
        if status not in STEP_ENDED:
            return None
        step_id = str(data.get("id") or "")
        name = str(data.get("name") or "")
        ended_at = data.get("ended_at")
        at = float(now if now is not None else (ended_at if isinstance(ended_at, (int, float)) else time.time()))
        if name == "context_compaction":
            if status != "done" or step_id == PRE_TURN_COMPACT_ID or (step_id and step_id in self.seen_compactions):
                return None
            if step_id:
                self.seen_compactions.add(step_id)
            self.compactions.append(at)
            return self._check_compactions(at)
        if status == "failed":
            if step_id and step_id in self.seen_failed:
                return None
            if step_id:
                self.seen_failed.add(step_id)
            key = _step_signature(name, data.get("detail"))
            if key is None:
                self.failed_key, self.failed_streak = None, 0
                return None
            if key == self.failed_key:
                self.failed_streak += 1
            else:
                self.failed_key, self.failed_streak = key, 1
            if self.failed_streak >= FAILED_STEP_STREAK:
                title, detail = key
                shown = detail[:77] + "..." if len(detail) > 80 else detail
                self.tripped = {
                    "reason": "failed_step_loop",
                    "count": self.failed_streak,
                    "step": title,
                    "detail": f"连续 {self.failed_streak} 次重复执行相同的失败步骤（{title}：{shown}）",
                }
                return dict(self.tripped)
            return None
        self.failed_key, self.failed_streak = None, 0
        return None

    def _check_compactions(self, now: float) -> dict[str, Any] | None:
        total = len(self.compactions)
        if total >= COMPACT_TURN_LIMIT:
            self.tripped = {
                "reason": "compaction_limit",
                "count": total,
                "detail": f"单轮自动压缩累计达到 {total} 次，触发防死循环保护",
            }
            return dict(self.tripped)
        cutoff = now - COMPACT_BURST_WINDOW
        recent = [ts for ts in self.compactions if ts >= cutoff]
        if len(recent) >= COMPACT_BURST_COUNT:
            span = max(1, round(now - recent[0]))
            window = f"{max(1, round(span / 60))} 分钟内" if span >= 60 else f"{span} 秒内"
            self.tripped = {
                "reason": "compaction_burst",
                "count": len(recent),
                "span_seconds": span,
                "detail": f"{window}连续自动压缩 {len(recent)} 次（15 分钟阈值 {COMPACT_BURST_COUNT} 次），怀疑上下文窗口或压缩阈值异常",
            }
            return dict(self.tripped)
        return None


def stopped_text(job: Any) -> str:
    """Plain words for a turn stopped by ``LoopGuard``, after ``任务 #N：``."""
    found = getattr(job, "loop_stop", None) or {}
    detail = str(found.get("detail") or "").strip().rstrip("。")
    lead = f"检测到异常循环（{detail}），已自动停下这一轮，不会自动重试。" if detail else "检测到异常高频压缩或重复失败，已自动停下这一轮，不会自动重试。"
    return lead + "可以点“看原因”排查，或换个模型在新会话里接着做。"
