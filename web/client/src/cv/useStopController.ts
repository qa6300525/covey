import { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import type { OutboxView, SnapshotTopic, TurnView } from '@shared/api.interface';
import { newOpId, useSendOutbox } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { opWords } from './opWords';
import { useTrackedOp } from './sendOp';

/**
 * 话题停止控制器（T765 F2 + T1130 + Neon 评审补齐）：
 * - 单用独立 mutation（stopSend），不与发言共用；
 * - 记下点击时正在跑的 job，停完后排队的下一条任务开跑或 15 秒内新开一轮时停止钮不误锁；
 * - 请求失败早于 0ms 定时器时不复活；同一帧连点只发一条；
 * - 识别 v58 服务端推来的 progress.stopping / turn.stopping，并在回执办成后最多锁 15 秒。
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
    () => [...turns].reverse().find((t: TurnView) => t.status === 'running')?.job_id ?? '',
    [turns],
  );

  useEffect(() => {
    setStopOp(null);
    stopClicked.current = '';
  }, [topicKey]);

  useEffect(() => {
    if (!running) setStopOp(null);
  }, [running]);

  useEffect(() => {
    if (!stopOp || stopTr?.phase !== 'done') return undefined;
    const timer: number = window.setTimeout(
      () => setStopOp((cur) => (cur?.id === stopOp.id ? null : cur)),
      Math.max(0, 15000 - (Date.now() - stopTr.at)),
    );
    return () => window.clearTimeout(timer);
  }, [stopOp, stopTr?.phase, stopTr?.at]);

  const stop = (): void => {
    if (stopClicked.current) return;
    const id: string = newOpId();
    const job: string = liveJob;
    stopClicked.current = id;
    const settled = (): void => {
      if (stopClicked.current === id) stopClicked.current = '';
    };
    stopSend.mutate(
      { op_id: id, kind: 'stop', topic_key: topicKey, payload: room?.lead ? { room: true } : {} },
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

  const outboxPending: boolean = outbox.some((o: OutboxView) => o.kind === 'stop' && o.state === 'new');
  const askedStop: boolean = running && (!!topic?.progress?.stopping || turns.some((t: TurnView) => t.status === 'running' && !!t.stopping));
  const stopping: boolean = outboxPending || askedStop || (!!stopOp && (!stopOp.job || stopOp.job === liveJob)
    && (!stopOp.posted || stopTr?.phase === 'waiting' || (stopTr?.phase === 'done' && running && Date.now() - stopTr.at < 15000)));

  return { stopPending: stopping, stopping, stop };
}
