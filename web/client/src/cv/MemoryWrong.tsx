/** 记忆的「不对」：撤销这一轮刚记下的那一条（T1171 从 V34Bits.tsx 拆出）。 */
import React from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { RoomResponse, TurnsResponse, TurnView, MemoryUndoPayload } from '@shared/api.interface';
import { newOpId, ROOM_KEY, turnsKey, useWebOps } from '@client/src/hooks/use-workbench';
import { useOutboxOp, type OpResult } from './sendOp';
import { canDo } from './webOps';
import './webops.css';

/** 撤销办好后，把这一轮那条记忆在页面缓存里改成已撤销（Covey 已改了任务记录、推了这一轮；对话按 seq 增量取，做完的轮次不会再取到）。
 * 先停掉在路上的那次取数，免得它拿改之前的缓存合并回来盖掉 */
async function markUndone(qc: QueryClient, topicKey: string, jobId: string, entryId: string): Promise<void> {
  const patch = (t: TurnView): TurnView =>
    t.job_id === jobId && t.notes?.some((n) => n.entry_id === entryId && n.kind === 'remembered')
      ? { ...t, notes: t.notes.map((n) => (n.entry_id === entryId && n.kind === 'remembered' ? { ...n, kind: 'undone' } : n)) }
      : t;
  await Promise.all([qc.cancelQueries({ queryKey: turnsKey(topicKey) }), qc.cancelQueries({ queryKey: ROOM_KEY })]);
  qc.setQueryData<TurnsResponse>(turnsKey(topicKey), (prev) => (prev ? { ...prev, turns: prev.turns.map(patch) } : prev));
  // 大厅和专项页负责人对话的几份都改（T1144：专项的那份键以 ROOM_KEY 开头）
  qc.setQueriesData<RoomResponse>({ queryKey: ROOM_KEY }, (prev) => (prev ? { ...prev, turns: prev.turns.map(patch) } : prev));
  void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
  void qc.invalidateQueries({ queryKey: ROOM_KEY });
}

/** 记忆的「不对」（同答案卡上的不对）：撤销这一轮刚记下的这一条，办好后这一行原地变成“已撤销”；Covey 不认 memory_undo（旧版）时
 * 只写一行去飞书点的说明 */
export const MemoryWrong: React.FC<{ topicKey: string; jobId: string | null | undefined; entryId: string | undefined }> = ({ topicKey, jobId, entryId }) => {
  const ops = useWebOps();
  const qc: QueryClient = useQueryClient();
  const op = useOutboxOp();
  if (!canDo(ops, 'memory_undo') || !entryId || !jobId || !/^\d+$/u.test(jobId) || !topicKey) {
    return <span className="t3 mem-undo">记错了在飞书答案卡上点「不对」</span>;
  }
  if (op.phase === 'done') return <span className="t3 mem-undo">{op.line}</span>;
  return (
    <>
      <button type="button" className="wrong" disabled={op.busy} title="这条记错了：撤销它，以后不再照着做"
        onClick={() => {
          void op.run({ op_id: newOpId(), kind: 'memory_undo', topic_key: topicKey, payload: { job_id: jobId, entry_id: entryId } satisfies MemoryUndoPayload }).then((r: OpResult) => {
            if (r.phase === 'done') void markUndone(qc, topicKey, jobId, entryId);
          });
        }}>
        不对
      </button>
      {op.line ? <span className={`t3 mem-undo${op.phase === 'failed' || op.phase === 'unsent' ? ' bad' : ''}`}>{op.line}</span> : null}
    </>
  );
};
