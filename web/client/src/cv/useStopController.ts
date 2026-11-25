import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import type { OutboxView } from '@shared/api.interface';
import { newOpId, useSendOutbox } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { opWords } from './opWords';

/** 话题停止控制器：维护「停止中…」乐观锁定态，在任务停下、切换话题、失败回执或 20 秒超时后自动解锁 */
export function useStopController(topicKey: string, running: boolean, outbox: OutboxView[]): {
  stopPending: boolean;
  stop: () => void;
} {
  const send = useSendOutbox();
  const [stopOp, setStopOp] = useState<{ id: string; topic: string } | null>(null);
  const stopRow: OutboxView | undefined = stopOp ? outbox.find((o: OutboxView) => o.op_id === stopOp.id) : undefined;
  const stopPending: boolean = (stopOp?.topic === topicKey)
    || outbox.some((o: OutboxView) => o.kind === 'stop' && o.state === 'new');

  useEffect(() => {
    if (!stopOp) return undefined;
    if (stopOp.topic !== topicKey || !running || stopRow?.state === 'failed') {
      setStopOp(null);
      return undefined;
    }
    const timer: number = window.setTimeout(() => setStopOp(null), 20000);
    return () => window.clearTimeout(timer);
  }, [stopOp, topicKey, running, stopRow?.state]);

  const stop = (): void => {
    if (stopPending) return;
    const id: string = newOpId();
    setStopOp({ id, topic: topicKey });
    send.mutate(
      { op_id: id, kind: 'stop', topic_key: topicKey, payload: {} },
      {
        onError: (e: Error) => {
          setStopOp((cur) => (cur?.id === id ? null : cur));
          toast.error(opWords('unsent', errorText(e)));
        },
      },
    );
  };

  return { stopPending, stop };
}
