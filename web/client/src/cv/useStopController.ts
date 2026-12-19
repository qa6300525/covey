import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { toast } from 'sonner';
import type { OutboxView, SnapshotTopic, TurnView } from '@shared/api.interface';
import { normalizeJobId } from '@shared/liveStage';
import { newOpId, useSendOutbox } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import {
  buildStopPayload,
  computeStoppingState,
  matchActiveStopForTurn,
  runningTargetJobId,
  STOP_HOLD_MS,
  type ActiveStopEntry,
} from './opTrack';
import { opWords } from './opWords';
import { useTrackedOp } from './sendOp';

export { buildStopPayload, computeStoppingState, matchActiveStopForTurn, runningTargetJobId, STOP_HOLD_MS, type ActiveStopEntry };

const activeStops = new Map<string, ActiveStopEntry>();
const stopListeners = new Set<() => void>();

function notifyStopListeners(): void {
  stopListeners.forEach((l: () => void) => l());
}

function setActiveStop(topicKey: string, entry: ActiveStopEntry | null): void {
  if (!topicKey) return;
  const prev: ActiveStopEntry | undefined = activeStops.get(topicKey);
  if (!entry) {
    if (!prev) return;
    activeStops.delete(topicKey);
    notifyStopListeners();
    return;
  }
  if (
    prev
    && prev.opId === entry.opId
    && prev.targetJobId === entry.targetJobId
    && prev.posted === entry.posted
    && prev.phase === entry.phase
    && prev.at === entry.at
  ) {
    return;
  }
  activeStops.set(topicKey, entry);
  notifyStopListeners();
}

/** 查询本会话是否对指定话题的指定 job_id 存在生效中的乐观停止意图 */
export function hasActiveStopForTurn(
  topicKey: string | undefined,
  jobId: string | number | null | undefined,
  nowMs: number = Date.now(),
): boolean {
  if (!topicKey) return false;
  return matchActiveStopForTurn(activeStops.get(topicKey), jobId, nowMs);
}

/** 仅对运行中轮次订阅本话题的乐观停止意图，点停当帧立刻反馈、切轮后绝不错贴到新轮 */
export function useTurnOptimisticStopping(
  topicKey: string | undefined,
  jobId: string | number | null | undefined,
  live: boolean,
): boolean {
  const entry: ActiveStopEntry | undefined = useSyncExternalStore(
    (cb: () => void) => {
      if (!live || !topicKey) return () => undefined;
      stopListeners.add(cb);
      return () => stopListeners.delete(cb);
    },
    () => (live && topicKey ? activeStops.get(topicKey) : undefined),
  );
  return live && matchActiveStopForTurn(entry, jobId);
}

/**
 * 话题停止控制器（T765 F2 + T1130 + Neon 评审补齐 + W51 FEAT-024 排队接棒防串号）：
 * - 单用独立 mutation（stopSend），不与发言共用；
 * - 记下点击时正在跑的 target_job_id，切轮或快照 progress.job_id > targetJob 时立即单调收敛，不误锁新轮；
 * - 请求失败早于 0ms 定时器时不复活；同一帧连点只发一条；
 * - 识别服务端推来的 progress.stopping / turn.stopping，并在回执办成后最多锁 15 秒。
 */
export function useStopController(
  topicKey: string,
  running: boolean,
  outbox: OutboxView[],
  topic?: SnapshotTopic,
  turns: readonly TurnView[] = [],
  room?: { lead?: { key: string; project: string } },
): {
  stopPending: boolean;
  stopping: boolean;
  stop: () => void;
} {
  const stopSend = useSendOutbox();
  const [stopOp, setStopOp] = useState<{ id: string; posted: boolean; job: string } | null>(null);
  const stopTr = useTrackedOp(stopOp?.id);
  const stopFailed = useRef<Set<string>>(new Set());
  const stopClicked = useRef<string>('');
  const liveJob: string = useMemo(
    () => runningTargetJobId(turns, topicKey) || normalizeJobId(topic?.progress?.job_id),
    [turns, topicKey, topic?.progress?.job_id],
  );
  const progJob: string = normalizeJobId(topic?.progress?.job_id);
  const stopOpJob: string = normalizeJobId(stopOp?.job);
  const switchedJob: boolean = Boolean(stopOpJob && liveJob && stopOpJob !== liveJob);
  const snapHandedOver: boolean = Boolean(stopOpJob && progJob && Number(progJob) > Number(stopOpJob));

  useEffect(() => {
    setStopOp(null);
    stopClicked.current = '';
  }, [topicKey]);

  // 话题停下、任务已切到新一轮、或快照 progress.job_id 单调推进超过目标任务号时，立即清理过期停止意图（仍在发 POST 的除外）
  useEffect(() => {
    if (!running || (stopOp?.posted && (switchedJob || snapHandedOver))) {
      setStopOp(null);
    }
  }, [running, stopOp?.posted, switchedJob, snapHandedOver]);

  // 回执办成后最多锁 15 秒：绑定 stopOp 而非实时派生值，避免 liveJob 短暂抖动误清定时器
  useEffect(() => {
    if (!stopOp || stopTr?.phase !== 'done') return undefined;
    const opId: string = stopOp.id;
    const timer: number = window.setTimeout(
      () => setStopOp((cur) => (cur?.id === opId ? null : cur)),
      Math.max(0, STOP_HOLD_MS - (Date.now() - stopTr.at)),
    );
    return () => window.clearTimeout(timer);
  }, [stopOp, stopTr?.phase, stopTr?.at]);

  // 同步当前话题的在途乐观停止意图，供运行中的过程卡立刻展示“正在停…”且不错贴下一轮
  useEffect(() => {
    if (!topicKey || !stopOp || !running || switchedJob || snapHandedOver || stopTr?.phase === 'failed' || stopTr?.phase === 'timeout') {
      setActiveStop(topicKey, null);
      return;
    }
    setActiveStop(topicKey, {
      opId: stopOp.id,
      targetJobId: stopOp.job,
      posted: stopOp.posted,
      phase: stopTr?.phase,
      at: stopTr?.at ?? Date.now(),
    });
  }, [topicKey, stopOp, running, switchedJob, snapHandedOver, stopTr?.phase, stopTr?.at]);

  useEffect(() => () => setActiveStop(topicKey, null), [topicKey]);

  const stop = (): void => {
    if (stopClicked.current) return;
    const id: string = newOpId();
    const job: string = liveJob;
    stopClicked.current = id;
    const settled = (): void => {
      if (stopClicked.current === id) stopClicked.current = '';
    };
    stopSend.mutate(
      { op_id: id, kind: 'stop', topic_key: topicKey, payload: buildStopPayload(Boolean(room?.lead), job) },
      {
        onSuccess: () => {
          settled();
          setStopOp({ id, posted: true, job });
        },
        onError: (e: Error) => {
          settled();
          stopFailed.current.add(id);
          setStopOp((cur) => (cur?.id === id ? null : cur));
          toast.error(opWords('unsent', errorText(e)));
        },
      },
    );
    window.setTimeout(() => setStopOp((cur) => (stopFailed.current.has(id) || cur?.id === id ? cur : { id, posted: false, job })), 0);
  };

  const hasLiveTurn: boolean = turns.some(
    (t: TurnView) => t.role !== 'owner' && t.role !== 'event' && t.status === 'running' && (!t.topic_key || t.topic_key === topicKey),
  );
  const turnStopping: boolean = turns.some(
    (t: TurnView) => t.role !== 'owner' && t.role !== 'event' && t.status === 'running' && (!t.topic_key || t.topic_key === topicKey) && !!t.stopping,
  );
  const stopping: boolean = computeStoppingState({
    running,
    topicKey,
    liveJob,
    outbox,
    turnStopping,
    topicStopping: switchedJob ? false : topic?.progress?.stopping,
    topicProgressJob: topic?.progress?.job_id,
    hasLiveTurn,
    stopOp,
    stopPhase: stopTr?.phase,
    stopAt: stopTr?.at,
    nowMs: Date.now(),
  });

  return { stopPending: stopping, stopping, stop };
}
