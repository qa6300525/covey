import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { TurnsResponse, TurnView } from '@shared/api.interface';
import { fetchTurns, postOutbox } from '@client/src/api/workbench';
import { newOpId, SNAPSHOT_KEY, turnsKey } from '@client/src/hooks/use-workbench';
import { addPending, patchPending, removePending } from '@client/src/lib/conv-store';
import { errorText } from '@client/src/lib/workbench-format';
import { waitOutbox } from './sendOp';

/** 历史消息编辑重发控制器：乐观裁剪后续轮次、轮询 edit_resend 回执并在失败时回滚 */
export function useEditResend(topicKey: string, enabled: boolean): {
  rewinding: boolean;
  canEditResend: boolean;
  handleEditResend: (seq: number, editedText: string) => Promise<void>;
} {
  const qc = useQueryClient();
  const [rewinding, setRewinding] = useState<boolean>(false);
  const canEditResend: boolean = enabled && !rewinding;
  // 切走（换话题、离开页面）就不再等这条回执（T86 体检 #20b）
  const alive = useRef<AbortController | null>(null);
  useEffect(() => () => alive.current?.abort(), [topicKey]);

  const handleEditResend = useCallback(async (seq: number, editedText: string): Promise<void> => {
    if (!canEditResend) return;
    const opId: string = newOpId();
    alive.current?.abort();
    const ctl = new AbortController();
    alive.current = ctl;
    setRewinding(true);
    const prev = qc.getQueryData<TurnsResponse>(turnsKey(topicKey));
    if (prev) {
      qc.setQueryData<TurnsResponse>(turnsKey(topicKey), {
        ...prev,
        turns: prev.turns.filter((t: TurnView) => t.seq < seq),
        question: null,
      });
    }
    // at 和别处的待发气泡一样是毫秒（以前写成了秒，气泡的“发出多久”算错）
    addPending(topicKey, { id: opId, text: editedText, at: Date.now(), baseSeq: Math.max(0, seq - 1), phase: 'sending' });
    try {
      const posted = await postOutbox(
        { op_id: opId, kind: 'edit_resend', topic_key: topicKey, payload: { seq, text: editedText } },
        { waitMs: 2000, signal: ctl.signal },
      );
      patchPending(topicKey, opId, { phase: 'sent' });
      const st = posted.state === 'done' || posted.state === 'failed'
        ? { state: posted.state, message: posted.message ?? '' }
        : await waitOutbox(opId, { ms: 15000, signal: ctl.signal });
      if (ctl.signal.aborted) return;
      const replaceTurnsAtomically = async (): Promise<void> => {
        try {
          const fresh = await fetchTurns(topicKey, null, null, ctl.signal);
          if (!ctl.signal.aborted) qc.setQueryData<TurnsResponse>(turnsKey(topicKey), fresh);
        } catch {
          void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
        }
      };
      if (st?.state === 'done') {
        removePending(topicKey, [opId]);
        void replaceTurnsAtomically();
        void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
        toast.message(st.message || '已回退并重新开始执行');
        return;
      }
      if (st?.state === 'failed') {
        removePending(topicKey, [opId]);
        // 不拿开始时那份旧缓存盖回去（等的这段时间里可能已经有新内容），直接重取
        void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
        toast.error(st.message || '回退重发失败');
        return;
      }
      removePending(topicKey, [opId]);
      void replaceTurnsAtomically();
      toast.message('已发出回退重发请求，等待 Covey 同步…');
    } catch (err: unknown) {
      removePending(topicKey, [opId]);
      // 没发出去：Covey 没动过这个话题，开始时那份就是现在的样子，放回去免得后面几轮闪没再出来；顺手重取一次
      if (prev && !qc.isFetching({ queryKey: turnsKey(topicKey) })) qc.setQueryData<TurnsResponse>(turnsKey(topicKey), prev);
      void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
      toast.error(errorText(err));
    } finally {
      if (alive.current === ctl) alive.current = null;
      setRewinding(false);
    }
  }, [canEditResend, qc, topicKey]);

  return { rewinding, canEditResend, handleEditResend };
}
