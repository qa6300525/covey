import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, Check, Copy, CornerDownRight, ListOrdered, Maximize2, Pencil, RotateCcw, X } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { QueuedInputView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, SNAPSHOT_KEY, turnsKey } from '@client/src/hooks/use-workbench';
import { mergeQueuedInputs } from './composerText';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';
import { ThemeLayer } from './ThemeLayer';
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
  /** 外部（如双击 Esc / 空框 ↑ 撤回）正在隐藏的排队项 ID */
  externalHiddenIds?: ReadonlySet<string>;
  /** 编辑中途排队项已被消费出队时，把草稿无损放回主输入框 */
  onRecallToComposer?: (text: string) => void;
  /** 通知父层当前是否处于编辑排队消息状态（用于阻断双击 Esc 误触发） */
  onEditingChange?: (editing: boolean) => void;
}

/** Codex 风格的待发消息队列栏（贴在输入框上方）：执行前随时可原地/全屏编辑、删除、或一键改为立即插入本轮 */
export const QueuedTray: React.FC<QueuedTrayProps> = ({
  topicKey,
  items,
  running,
  afterSubagents = false,
  optimisticItems = [],
  onOptimisticRemove,
  externalHiddenIds,
  onRecallToComposer,
  onEditingChange,
}) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingOrigin, setEditingOrigin] = useState<string>('');
  const [editText, setEditText] = useState<string>('');
  const [fullscreen, setFullscreen] = useState<boolean>(false);
  const [hiddenIds, setHiddenIds] = useState<Set<string>>(() => new Set());
  const [textOverrides, setTextOverrides] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const fsTextareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    setEditingId(null);
    setEditingOrigin('');
    setEditText('');
    setFullscreen(false);
    setHiddenIds(new Set());
    setTextOverrides({});
    setBusyId(null);
  }, [topicKey]);

  useEffect(() => {
    onEditingChange?.(editingId !== null);
    return () => {
      if (editingId !== null) onEditingChange?.(false);
    };
  }, [editingId, onEditingChange]);

  const combinedHidden = useMemo(() => {
    if (!externalHiddenIds?.size) return hiddenIds;
    const next = new Set<string>(hiddenIds);
    externalHiddenIds.forEach((id: string) => next.add(id));
    return next;
  }, [hiddenIds, externalHiddenIds]);

  const merged: QueuedInputView[] = useMemo(
    () => mergeQueuedInputs(items, optimisticItems, combinedHidden, textOverrides),
    [items, optimisticItems, combinedHidden, textOverrides],
  );

  const editingItem: QueuedInputView | undefined = editingId
    ? merged.find((x: QueuedInputView) => x.id === editingId)
    : undefined;
  const editingGone: boolean = editingId !== null && !editingItem;

  useEffect(() => {
    if (!fullscreen || !editingId) return undefined;
    const raf = window.requestAnimationFrame(() => {
      const el = fsTextareaRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      }
    });
    const onKey = (e: KeyboardEvent): void => {
      if (e.isComposing) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        setEditingId(null);
        setEditingOrigin('');
        setEditText('');
        setFullscreen(false);
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('keydown', onKey, true);
    };
  }, [fullscreen, editingId]);

  if (!merged.length && !editingGone) return null;

  const refresh = (): void => {
    void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
    void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
  };

  const startEdit = (it: QueuedInputView, forceFullscreen = !desktop): void => {
    setEditingId(it.id);
    setEditingOrigin(it.text);
    setEditText(it.text);
    setFullscreen(forceFullscreen);
  };

  const cancelEdit = (): void => {
    setEditingId(null);
    setEditingOrigin('');
    setEditText('');
    setFullscreen(false);
  };

  const copyDraft = (): void => {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(editText).then(() => toast.message('已复制草稿内容'));
    }
  };

  const putDraftBack = (): void => {
    const draft: string = editText.trim();
    if (draft && onRecallToComposer) {
      onRecallToComposer(draft);
      toast.message('已将草稿放回输入框');
    }
    cancelEdit();
  };

  const saveEdit = (it: QueuedInputView): void => {
    const next = editText.trim();
    if (!next) {
      toast.error('内容不能为空');
      return;
    }
    if (next === editingOrigin && next === it.text) {
      cancelEdit();
      return;
    }
    setTextOverrides((prev) => ({ ...prev, [it.id]: next }));
    setEditingId(null);
    setEditingOrigin('');
    setEditText('');
    setFullscreen(false);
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

  const fullscreenModal = editingId !== null && fullscreen
    ? createPortal(
      <ThemeLayer>
        <div
          className="qt-fs-wrap"
          role="dialog"
          aria-modal="true"
          aria-label="编辑排队消息"
          data-testid="queued-fullscreen-editor"
        >
          <div className="qt-fs-head">
            <button type="button" className="qt-fs-btn" onClick={cancelEdit} aria-label="取消编辑">
              <X /> 取消
            </button>
            <span className="qt-fs-title">编辑排队消息</span>
            {editingItem ? (
              <button
                type="button"
                className="qt-fs-btn pri"
                onClick={() => saveEdit(editingItem)}
                data-testid="queued-fs-save"
              >
                <Check /> 保存
              </button>
            ) : (
              <button type="button" className="qt-fs-btn pri" onClick={putDraftBack}>
                <RotateCcw /> 放回输入框
              </button>
            )}
          </div>
          {editingGone ? (
            <div className="qt-gone-bar" role="status">
              <AlertTriangle />
              <span>这条排队消息已开始执行，你的编辑草稿已保留</span>
              <button type="button" className="qt-btn" onClick={copyDraft}><Copy /> 复制</button>
              {onRecallToComposer ? (
                <button type="button" className="qt-btn pri" onClick={putDraftBack}>放回输入框</button>
              ) : null}
            </div>
          ) : null}
          <div className="qt-fs-body">
            <textarea
              ref={fsTextareaRef}
              className="qt-fs-ta"
              value={editText}
              placeholder="编辑待发排队消息…"
              aria-label="编辑排队消息正文"
              onChange={(e) => setEditText(e.target.value)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && editingItem) {
                  e.preventDefault();
                  saveEdit(editingItem);
                }
              }}
            />
          </div>
          <div className="qt-fs-foot">
            <span className="qt-hint">{desktop ? '⌘/Ctrl+Enter 保存 · Esc 取消' : '点右上角保存 · 随时可取消'}</span>
            {!editingGone && editingItem ? (
              <button type="button" className="qt-fs-btn pri" onClick={() => saveEdit(editingItem)}>
                <Check /> 保存修改
              </button>
            ) : null}
          </div>
        </div>
      </ThemeLayer>,
      document.body,
    )
    : null;

  return (
    <>
      {merged.length || (editingGone && !fullscreen) ? (
        <div className="qt-tray" role="region" aria-label="待发消息队列" data-testid="queued-tray">
          <div className="qt-head">
            <ListOrdered className="qt-ic" aria-hidden="true" />
            <span className="qt-title">待发队列 · {merged.length} 条</span>
            <span className="qt-sub">
              {running
                ? (desktop ? '当前轮结束后自动依次执行 · 双击 Esc 或空框按 ↑ 可撤回' : '当前轮结束后自动依次执行 · 点文字可全屏编辑')
                : afterSubagents
                  ? '子 Agent 交回、主模型看完后自动依次执行 · 执行前可改可删'
                  : '已暂停自动出队 · 可点右侧立即发送或编辑删除'}
            </span>
          </div>
          <div className="qt-list">
            {editingGone && !fullscreen ? (
              <div className="qt-item editing" key={`gone-${editingId}`}>
                <div className="qt-edit-box">
                  <div className="qt-gone-bar" role="status">
                    <AlertTriangle />
                    <span>这条排队消息已开始执行，草稿已保留</span>
                  </div>
                  <textarea
                    className="qt-textarea"
                    rows={Math.min(6, Math.max(2, editText.split('\n').length))}
                    value={editText}
                    onChange={(e) => setEditText(e.target.value)}
                  />
                  <div className="qt-edit-acts">
                    <span className="qt-hint">可复制或放回主输入框</span>
                    <button type="button" className="qt-btn" onClick={copyDraft}><Copy /> 复制</button>
                    {onRecallToComposer ? (
                      <button type="button" className="qt-btn pri" onClick={putDraftBack}>放回输入框</button>
                    ) : null}
                    <button type="button" className="qt-btn" onClick={cancelEdit}>关闭</button>
                  </div>
                </div>
              </div>
            ) : null}
            {merged.map((it, idx) => {
              const isEditing = editingId === it.id && !fullscreen;
              const isBusy = busyId === it.id;
              return (
                <div className={`qt-item${isEditing ? ' editing' : ''}`} key={it.id} data-testid="queued-item">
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
                        <button type="button" className="qt-btn" onClick={() => setFullscreen(true)} title="全屏编辑">
                          <Maximize2 /> 全屏
                        </button>
                        <button type="button" className="qt-btn" onClick={cancelEdit}>取消</button>
                        <button type="button" className="qt-btn pri" onClick={() => saveEdit(it)}>
                          <Check /> 保存
                        </button>
                      </div>
                    </div>
                  ) : (
                    <>
                      <div
                        className="qt-text"
                        onClick={() => { if (!desktop) startEdit(it, true); }}
                        onDoubleClick={() => startEdit(it, !desktop)}
                        title={desktop ? '双击或点右侧编辑按钮可修改' : '点此全屏编辑'}
                      >
                        {it.text}
                      </div>
                      <div className="qt-acts">
                        <button
                          type="button"
                          className="qt-act"
                          disabled={isBusy}
                          onClick={() => startEdit(it, !desktop)}
                          title={desktop ? '编辑这条排队消息' : '全屏编辑这条排队消息'}
                          aria-label="编辑"
                          data-testid="queued-edit-btn"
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
                          data-testid="queued-steer-btn"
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
      ) : null}
      {fullscreenModal}
    </>
  );
};
