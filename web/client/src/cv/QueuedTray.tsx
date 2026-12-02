import React, { useState } from 'react';
import { CornerDownRight, ListOrdered, Pencil, Check, X } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { QueuedInputView } from '@shared/api.interface';
import { newOpId, SNAPSHOT_KEY, turnsKey } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';
import { ConfirmButton } from './ui';
import './queued.css';

export interface QueuedTrayProps {
  topicKey: string;
  items: QueuedInputView[];
  running: boolean;
  /** 只有子 Agent 在做（v37）：队列等子 Agent 交回、主模型看完再发；“立即发送”不等，会和子 Agent 同时在工作区里干活 */
  afterSubagents?: boolean;
  optimisticItems?: QueuedInputView[];
  onOptimisticRemove?: (id: string) => void;
}

/** Codex 风格的待发消息队列栏（贴在输入框上方）：执行前随时可原地编辑、删除、或一键改为立即插入本轮 */
export const QueuedTray: React.FC<QueuedTrayProps> = ({
  topicKey,
  items,
  running,
  afterSubagents = false,
  optimisticItems = [],
  onOptimisticRemove,
}) => {
  const qc = useQueryClient();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editText, setEditText] = useState<string>('');
  const [hiddenIds, setHiddenIds] = useState<Set<string>>(() => new Set());
  const [textOverrides, setTextOverrides] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);

  // 合并服务端已落盘队列与尚未同步回来的乐观入队项
  const merged: QueuedInputView[] = [];
  const seen = new Set<string>();
  for (const it of items) {
    if (hiddenIds.has(it.id)) continue;
    seen.add(it.id);
    merged.push(textOverrides[it.id] !== undefined ? { ...it, text: textOverrides[it.id] } : it);
  }
  for (const opt of optimisticItems) {
    if (seen.has(opt.id) || hiddenIds.has(opt.id)) continue;
    merged.push(textOverrides[opt.id] !== undefined ? { ...opt, text: textOverrides[opt.id] } : opt);
  }

  if (!merged.length) return null;

  const refresh = (): void => {
    void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
    void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
  };

  const startEdit = (it: QueuedInputView): void => {
    setEditingId(it.id);
    setEditText(it.text);
  };

  const cancelEdit = (): void => {
    setEditingId(null);
    setEditText('');
  };

  const saveEdit = (it: QueuedInputView): void => {
    const next = editText.trim();
    if (!next) {
      toast.error('内容不能为空');
      return;
    }
    if (next === it.text) {
      cancelEdit();
      return;
    }
    setTextOverrides((prev) => ({ ...prev, [it.id]: next }));
    setEditingId(null);
    setEditText('');
    setBusyId(it.id);
    void (async (): Promise<void> => {
      try {
        const r: OpResult = await sendOp({
          op_id: newOpId(),
          kind: 'queue_edit',
          topic_key: topicKey,
          payload: { item_id: it.id, text: next },
        });
        if (r.phase !== 'done') {
          setTextOverrides((prev) => {
            const cp = { ...prev };
            delete cp[it.id];
            return cp;
          });
          toast.error(opWords(r.phase, r.message));
          return;
        }
        toast.message('已更新排队消息');
        refresh();
      } finally {
        setBusyId((cur) => (cur === it.id ? null : cur));
      }
    })();
  };

  const removeOne = (it: QueuedInputView): void => {
    setHiddenIds((prev) => new Set([...prev, it.id]));
    onOptimisticRemove?.(it.id);
    if (editingId === it.id) cancelEdit();
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp({
        op_id: newOpId(),
        kind: 'queue_remove',
        topic_key: topicKey,
        payload: { item_id: it.id },
      });
      if (r.phase !== 'done') {
        setHiddenIds((prev) => {
          const next = new Set(prev);
          next.delete(it.id);
          return next;
        });
        toast.error(opWords(r.phase, r.message));
        return;
      }
      refresh();
    })();
  };

  const steerOne = (it: QueuedInputView): void => {
    setHiddenIds((prev) => new Set([...prev, it.id]));
    onOptimisticRemove?.(it.id);
    if (editingId === it.id) cancelEdit();
    toast.message(running ? '已改为插入本轮' : '正在立即发送');
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp({
        op_id: newOpId(),
        kind: 'queue_steer',
        topic_key: topicKey,
        payload: { item_id: it.id },
      });
      if (r.phase !== 'done') {
        setHiddenIds((prev) => {
          const next = new Set(prev);
          next.delete(it.id);
          return next;
        });
        toast.error(opWords(r.phase, r.message));
        return;
      }
      refresh();
    })();
  };

  return (
    <div className="qt-tray" role="region" aria-label="待发消息队列">
      <div className="qt-head">
        <ListOrdered className="qt-ic" aria-hidden="true" />
        <span className="qt-title">待发队列 · {merged.length} 条</span>
        <span className="qt-sub">
          {running
            ? '当前轮结束后自动依次执行 · 执行前可改可删'
            : afterSubagents
              ? '子 Agent 交回、主模型看完后自动依次执行 · 执行前可改可删'
              : '已暂停自动出队 · 可点右侧立即发送或编辑删除'}
        </span>
      </div>
      <div className="qt-list">
        {merged.map((it, idx) => {
          const isEditing = editingId === it.id;
          const isBusy = busyId === it.id;
          return (
            <div className={`qt-item${isEditing ? ' editing' : ''}`} key={it.id}>
              <span className="qt-num">{idx + 1}</span>
              {isEditing ? (
                <div className="qt-edit-box">
                  <textarea
                    className="qt-textarea"
                    rows={Math.min(5, Math.max(2, editText.split('\n').length))}
                    value={editText}
                    autoFocus
                    onChange={(e) => setEditText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') {
                        e.preventDefault();
                        cancelEdit();
                      } else if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                        e.preventDefault();
                        saveEdit(it);
                      }
                    }}
                  />
                  <div className="qt-edit-acts">
                    <span className="qt-hint">Enter 保存 · Shift+Enter 换行 · Esc 取消</span>
                    <button type="button" className="qt-btn" onClick={cancelEdit}>取消</button>
                    <button type="button" className="qt-btn pri" onClick={() => saveEdit(it)}>
                      <Check /> 保存
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  <div className="qt-text" onDoubleClick={() => startEdit(it)} title="双击或点右侧编辑按钮可修改">
                    {it.text}
                  </div>
                  <div className="qt-acts">
                    <button
                      type="button"
                      className="qt-act"
                      disabled={isBusy}
                      onClick={() => startEdit(it)}
                      title="编辑这条排队消息"
                      aria-label="编辑"
                    >
                      <Pencil />
                    </button>
                    <button
                      type="button"
                      className="qt-act"
                      disabled={isBusy}
                      onClick={() => steerOne(it)}
                      title={running ? '不等本轮结束，立即作为补充插入当前轮' : afterSubagents ? '不等子 Agent 交回，立即发送（主模型会和子 Agent 同时在工作区里干活）' : '立即发送'}
                      aria-label={running ? '插入本轮' : '立即发送'}
                    >
                      <CornerDownRight />
                    </button>
                    <ConfirmButton
                      className="qt-act danger"
                      confirm="确认删除"
                      disabled={isBusy}
                      onConfirm={() => removeOne(it)}
                      title="移出队列（不发送）。删了收不回来，要再点一下"
                      label="删除"
                    >
                      <X />
                    </ConfirmButton>
                  </div>
                </>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
};
