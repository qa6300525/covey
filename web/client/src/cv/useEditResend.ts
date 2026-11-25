import { useCallback, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { TurnsResponse, TurnView } from '@shared/api.interface';
import { fetchOutboxStatus, postOutbox } from '@client/src/api/workbench';
import { newOpId, SNAPSHOT_KEY, turnsKey } from '@client/src/hooks/use-workbench';
import { addPending, patchPending, removePending } from '@client/src/lib/conv-store';
import { errorText } from '@client/src/lib/workbench-format';

/** 历史消息编辑重发控制器：乐观裁剪后续轮次、轮询 edit_resend 回执并在失败时回滚 */
export function useEditResend(topicKey: string, enabled: boolean): {
  rewinding: boolean;
  canEditResend: boolean;
  handleEditResend: (seq: number, editedText: string) => Promise<void>;
} {
  const qc = useQueryClient();
  const [rewinding, setRewinding] = useState<boolean>(false);
  const canEditResend: boolean = enabled && !rewinding;

  const handleEditResend = useCallback(async (seq: number, editedText: string): Promise<void> => {
    if (!canEditResend) return;
    const opId: string = newOpId();
    setRewinding(true);
    const prev = qc.getQueryData<TurnsResponse>(turnsKey(topicKey));
    if (prev) {
      qc.setQueryData<TurnsResponse>(turnsKey(topicKey), {
        ...prev,
        turns: prev.turns.filter((t: TurnView) => t.seq < seq),
        question: null,
      });
    }
    addPending(topicKey, { id: opId, text: editedText, at: Date.now() / 1000, baseSeq: Math.max(0, seq - 1), phase: 'sending' });
    try {
      await postOutbox({ op_id: opId, kind: 'edit_resend', topic_key: topicKey, payload: { seq, text: editedText } });
      patchPending(topicKey, opId, { phase: 'sent' });
      const deadline: number = Date.now() + 15000;
      while (Date.now() < deadline) {
        await new Promise((r) => window.setTimeout(r, 350));
        const st = await fetchOutboxStatus(opId);
        if (st.state === 'done') {
          removePending(topicKey, [opId]);
          qc.removeQueries({ queryKey: turnsKey(topicKey) });
          void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
          toast.message(st.message || '已回退并重新开始执行');
          return;
        }
        if (st.state === 'failed') {
          removePending(topicKey, [opId]);
          if (prev) qc.setQueryData<TurnsResponse>(turnsKey(topicKey), prev);
          void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
          toast.error(st.message || '回退重发失败');
          return;
        }
      }
      removePending(topicKey, [opId]);
      qc.removeQueries({ queryKey: turnsKey(topicKey) });
      toast.message('已发出回退重发请求，等待 Covey 同步…');
    } catch (err: unknown) {
      removePending(topicKey, [opId]);
      if (prev) qc.setQueryData<TurnsResponse>(turnsKey(topicKey), prev);
      toast.error(errorText(err));
    } finally {
      setRewinding(false);
    }
  }, [canEditResend, qc, topicKey]);

  return { rewinding, canEditResend, handleEditResend };
}
