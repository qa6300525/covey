import { useEffect, useMemo, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { OutboxView, SnapshotTopic, TurnView } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { isOverlayPhase, pendingOps, type PendingOp } from '@client/src/data/pendingOps';
import { sendOp, useTopicOverlayOps, type OpResult } from './sendOp';
import { isRunningTurn } from './lib';
import { AWAITING_CONFIRM_WORD, opWords, STOPPING_WORD } from './opWords';
import { buildStopPayload, computeStoppingState, runningTargetJobId } from './queuedState';

export { buildStopPayload, runningTargetJobId } from './queuedState';

const TARGET_JOB_RE = /^[1-9]\d{0,11}$/u;
const STOP_DONE_HOLD_MS = 15000;

/**
 * 停止按钮：点击后进入统一 pendingOps 薄层并展示“正在停…”，
 * 等满超时不静默回滚，转为温和的“等 Covey 确认”，直到话题停止或服务端明确拒绝才释放。
 */
export function useConvStop({ topicKey, room, turns, running, outbox, topic, targetJobId }: {
  topicKey: string;
  room: { lead?: { key: string; project: string } } | undefined;
  turns: TurnView[];
  running: boolean;
  outbox: OutboxView[];
  topic: SnapshotTopic | undefined;
  /** 可选覆盖：专项负责人对话优先从自身轮次算出正在运行的任务号 */
  targetJobId?: string;
}): { stop: () => Promise<OpResult | null>; stopping: boolean; stopLabel: string; stopTitle: string } {
  const qc = useQueryClient();
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  // 同一帧连点防重
  const stopClicked = useRef<string>('');
  const liveJob: string = useMemo(() => {
    if (targetJobId !== undefined) {
      const trimmed: string = targetJobId.trim();
      return TARGET_JOB_RE.test(trimmed) ? trimmed : '';
    }
    return runningTargetJobId(turns, topicKey);
  }, [targetJobId, turns, topicKey]);

  // 取本话题最新生效的停止操作，并按目标任务号过滤，避免旧任务的停止记录误锁新一轮
  const latestStop: PendingOp | undefined = useMemo(() => {
    let best: PendingOp | undefined;
    for (const op of topicOps) {
      if (op.kind !== 'stop' || op.intent.type !== 'stop' || !isOverlayPhase(op.phase)) continue;
      if (!best || op.createdAt >= best.createdAt) best = op;
    }
    return best;
  }, [topicOps]);

  const stopJob: string = latestStop && latestStop.intent.type === 'stop' ? (latestStop.intent.targetJobId ?? '') : '';
  const activeStop: PendingOp | undefined = latestStop && (!stopJob || stopJob === liveJob) ? latestStop : undefined;

  // 话题停下了，清理不再需要的停止意图（仍在发 POST 的除外）
  useEffect(() => {
    if (!running && latestStop && latestStop.phase !== 'sending') {
      pendingOps.remove(latestStop.opId);
    }
  }, [running, latestStop]);

  // 回执办成后最多锁 15 秒：到点清理并放开，不依赖别的数据变化
  useEffect(() => {
    if (!activeStop || activeStop.phase !== 'done') return undefined;
    const at: number = activeStop.doneAt ?? activeStop.createdAt;
    const wait: number = Math.max(0, STOP_DONE_HOLD_MS - (Date.now() - at));
    const timer: number = window.setTimeout(() => {
      const cur: PendingOp | undefined = pendingOps.get(activeStop.opId);
      if (cur && cur.phase === 'done') pendingOps.remove(activeStop.opId);
    }, wait);
    return () => window.clearTimeout(timer);
  }, [activeStop]);

  const stop = async (): Promise<OpResult | null> => {
    if (stopClicked.current) return null;
    const id: string = newOpId();
    const job: string = liveJob;
    stopClicked.current = id;
    const release = (): void => {
      if (stopClicked.current === id) stopClicked.current = '';
    };
    const res: OpResult = await sendOp(
      { op_id: id, kind: 'stop', topic_key: topicKey, payload: { ...buildStopPayload(!!room, job) } },
      qc,
      release,
    );
    release();
    if (res.phase === 'unsent') {
      toast.error(opWords('unsent', res.message));
    }
    return res;
  };

  const turnStopping: boolean = turns.some(
    (t: TurnView) => isRunningTurn(t) && (!t.topic_key || t.topic_key === topicKey) && !!t.stopping,
  );
  const stopOpView = activeStop ? { id: activeStop.opId, posted: activeStop.phase !== 'sending', job: stopJob } : null;
  const stopping: boolean = computeStoppingState({
    running,
    topicKey,
    liveJob,
    outbox,
    turnStopping,
    topicStopping: topic?.progress?.stopping,
    stopOp: stopOpView,
    stopPhase: activeStop?.phase,
    stopAt: activeStop?.doneAt ?? activeStop?.createdAt,
    nowMs: Date.now(),
  });
  const awaitingConfirm: boolean = activeStop?.phase === 'awaiting_confirm';
  return {
    stop,
    stopping,
    stopLabel: awaitingConfirm ? AWAITING_CONFIRM_WORD : STOPPING_WORD,
    stopTitle: awaitingConfirm ? opWords('timeout') : '',
  };
}
