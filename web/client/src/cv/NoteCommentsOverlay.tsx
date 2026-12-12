/**
 * 飞书直连笔记评论叠层（滚动保持 + 只读筛选 + 勾选反哺 AI）：
 * - 叠在内容区之上，底层精读正文由父容器设 inert 保持滚动位置不丢且屏蔽穿透聚焦；
 * - 支持「未解决 / 已解决」分栏、截断提示、单独刷新、去飞书回复外链；
 * - 支持多选评论后「填入输入框」或「发给处理」（复用去重发送目标列表并遵守已结束专项只读）；
 * - 按 Esc 先关本叠层并阻断冒泡，绝不外泄误停笔记栏或运行中 Agent。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  Check,
  Copy,
  CornerDownLeft,
  ExternalLink,
  MessageSquareText,
  RefreshCw,
  Send,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  LaunchData,
  LaunchPayload,
  NoteDocComment,
  NoteDocComments,
  SnapshotProject,
  SnapshotTopic,
} from '@shared/api.interface';
import { copyText } from '@client/src/lib/clipboard';
import { newOpId, useSnapshot } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { onDevice } from './launch';
import { launchPayload } from './launchRepos';
import { sendOp } from './sendOp';
import { usePaneFocused } from './PaneContext';
import { watchEscapeDismiss } from './popDismiss';
import {
  buildCommentsFeedbackPrompt,
  type NoteSendTargetKind,
  type NoteSendTargetOption,
} from './noteModel';
import { DEFAULT_FEISHU_LOGIN_CMD } from './NoteFeishuMenu';

export interface NoteCommentsOverlayProps {
  open: boolean;
  onClose: () => void;
  docTitle: string;
  docUrl?: string;
  comments: NoteDocComments | undefined;
  loading: boolean;
  error: string;
  loginHint?: string;
  composerReadOnly?: boolean;
  targetOptions: readonly NoteSendTargetOption[];
  project?: SnapshotProject;
  launchData?: LaunchData;
  onRefresh: () => void;
  onInsertComposer?: (markdown: string) => void;
  onNavigateTopic?: (topicKey: string) => void;
}

function looksLikeFeishuAuthError(msg: string): boolean {
  return /401|登录|授权|token|auth|过期|未登录/iu.test(msg);
}

export const NoteCommentsOverlay: React.FC<NoteCommentsOverlayProps> = ({
  open,
  onClose,
  docTitle,
  docUrl,
  comments,
  loading,
  error,
  loginHint,
  composerReadOnly = false,
  targetOptions,
  project,
  launchData,
  onRefresh,
  onInsertComposer,
  onNavigateTopic,
}) => {
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const [tab, setTab] = useState<'unresolved' | 'resolved'>('unresolved');
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [targetKind, setTargetKind] = useState<NoteSendTargetKind>('current_topic');
  const [sending, setSending] = useState<boolean>(false);
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);

  const paneFocused: boolean = usePaneFocused();
  const onCloseRef = useRef<() => void>(onClose);
  onCloseRef.current = onClose;
  const paneFocusedRef = useRef<boolean>(paneFocused);
  paneFocusedRef.current = paneFocused;

  useEffect(() => {
    if (!open) return undefined;
    return watchEscapeDismiss({
      onClose: () => onCloseRef.current(),
      isActive: () => paneFocusedRef.current,
      stopPropagation: true,
    });
  }, [open]);

  const unresolvedList: readonly NoteDocComment[] = comments?.unresolved ?? [];
  const resolvedList: readonly NoteDocComment[] = comments?.resolved ?? [];
  const activeList: readonly NoteDocComment[] = tab === 'unresolved' ? unresolvedList : resolvedList;

  const allById = useMemo(() => {
    const map = new Map<string, NoteDocComment>();
    for (const c of unresolvedList) map.set(c.comment_id, c);
    for (const c of resolvedList) map.set(c.comment_id, c);
    return map;
  }, [unresolvedList, resolvedList]);

  const selectedComments: NoteDocComment[] = useMemo(() => {
    const out: NoteDocComment[] = [];
    for (const id of selectedIds) {
      const c = allById.get(id);
      if (c) out.push(c);
    }
    return out;
  }, [selectedIds, allById]);

  const activeTarget: NoteSendTargetOption | undefined = useMemo(
    () => targetOptions.find((o: NoteSendTargetOption) => o.kind === targetKind) ?? targetOptions[0],
    [targetOptions, targetKind],
  );

  if (!open) return null;

  const toggleSelect = (id: string): void => {
    setSelectedIds((prev: Set<string>) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSelectAllActive = (): void => {
    if (!activeList.length) return;
    const allChecked: boolean = activeList.every((c: NoteDocComment) => selectedIds.has(c.comment_id));
    setSelectedIds((prev: Set<string>) => {
      const next = new Set(prev);
      for (const c of activeList) {
        if (allChecked) next.delete(c.comment_id);
        else next.add(c.comment_id);
      }
      return next;
    });
  };

  const handleInsert = (): void => {
    if (!onInsertComposer || selectedComments.length === 0) return;
    const prompt: string = buildCommentsFeedbackPrompt({
      docTitle,
      docUrl,
      comments: selectedComments,
    });
    if (!prompt) return;
    onInsertComposer(prompt);
    toast.success(`已将 ${selectedComments.length} 条评论填入输入框`);
  };

  const handleSend = async (): Promise<void> => {
    if (sending || !activeTarget || selectedComments.length === 0) return;
    const text: string = buildCommentsFeedbackPrompt({
      docTitle,
      docUrl,
      comments: selectedComments,
    });
    if (!text) return;
    setSending(true);
    try {
      let phase: 'done' | 'timeout' | 'failed' | 'unsent' = 'failed';
      let errMsg = '';
      if (activeTarget.kind === 'new_topic') {
        if (!launchData) {
          toast.error('当前无法读取新建话题配置，请稍后重试');
          return;
        }
        const targetProj: string | undefined = project?.key && launchData.supports_project ? project.key : undefined;
        const payload: LaunchPayload = launchPayload(launchData, launchData.preselect, text, [], onDevice(launchData, launchData.preselect), targetProj);
        const res = await sendOp({ op_id: newOpId(), kind: 'launch', payload: { ...payload } }, qc, undefined, undefined, 90_000);
        phase = res.phase;
        errMsg = res.message;
        if (phase === 'done') {
          const num: number = Number(/T(\d+)/u.exec(res.message)?.[1] ?? 0);
          const created = num ? snap?.topics.find((x: SnapshotTopic) => x.number === num) : undefined;
          toast.success(res.message || '已按所选评论新开话题', created && onNavigateTopic ? {
            action: { label: '去查看', onClick: () => onNavigateTopic(created.key) },
          } : undefined);
        }
      } else if (activeTarget.targetTopicKey) {
        const payload: Record<string, unknown> = activeTarget.kind === 'butler'
          ? { text, room: true }
          : { text };
        const res = await sendOp(
          { op_id: newOpId(), kind: 'say', topic_key: activeTarget.targetTopicKey, payload },
          qc,
        );
        phase = res.phase;
        errMsg = res.message;
        if (phase === 'done') {
          toast.success(`已将 ${selectedComments.length} 条评论发给 ${activeTarget.shortLabel}`);
        }
      }

      if (phase === 'timeout') {
        toast.message(`已提交待确认：请去 ${activeTarget.shortLabel} 确认是否已发出，避免重复发送`);
        return;
      }
      if (phase !== 'done') {
        toast.error(errMsg || '发送评论失败，请稍后重试');
        return;
      }
      setSelectedIds(new Set());
    } finally {
      setSending(false);
    }
  };

  const loginCmd: string = loginHint || DEFAULT_FEISHU_LOGIN_CMD;
  const handleCopyCmd = (): void => {
    void copyText(loginCmd, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('未能复制命令，请手动复制');
        return;
      }
      setCopiedCmd(true);
      toast.success('已复制登录命令');
      window.setTimeout(() => setCopiedCmd(false), 1800);
    });
  };

  const allActiveSelected: boolean = activeList.length > 0 && activeList.every((c: NoteDocComment) => selectedIds.has(c.comment_id));

  return (
    <div
      className="nr-cmt-overlay"
      role="dialog"
      aria-label="飞书文档评论"
      data-testid="note-comments-overlay"
      data-note-ui="1"
    >
      <div className="nr-cmt-head">
        <div className="nr-cmt-head-l">
          <MessageSquareText strokeWidth={1.6} aria-hidden="true" />
          <div className="nr-seg" role="tablist" aria-label="评论状态筛选">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'unresolved'}
              className={`nr-seg-btn short${tab === 'unresolved' ? ' is-on' : ''}`}
              data-testid="note-comments-tab-unresolved"
              onClick={() => setTab('unresolved')}
            >
              未解决 {unresolvedList.length > 0 ? `(${unresolvedList.length})` : ''}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'resolved'}
              className={`nr-seg-btn short${tab === 'resolved' ? ' is-on' : ''}`}
              data-testid="note-comments-tab-resolved"
              onClick={() => setTab('resolved')}
            >
              已解决 {resolvedList.length > 0 ? `(${resolvedList.length})` : ''}
            </button>
          </div>
        </div>
        <div className="nr-cmt-head-r">
          <button
            type="button"
            className="nr-ic-btn"
            data-testid="note-comments-refresh"
            aria-label="刷新评论"
            title="刷新评论"
            disabled={loading}
            onClick={onRefresh}
          >
            <RefreshCw strokeWidth={1.6} aria-hidden="true" />
          </button>
          {docUrl ? (
            <a
              className="nr-ic-btn"
              href={docUrl}
              target="_blank"
              rel="noreferrer"
              aria-label="去飞书查看或回复评论"
              title="去飞书查看或回复评论"
            >
              <ExternalLink strokeWidth={1.6} aria-hidden="true" />
            </a>
          ) : null}
          <button
            type="button"
            className="nr-ic-btn"
            data-testid="note-comments-close"
            aria-label="关闭评论叠层"
            title="返回正文（Esc）"
            onClick={onClose}
          >
            <X strokeWidth={1.6} aria-hidden="true" />
          </button>
        </div>
      </div>

      {comments?.truncated ? (
        <div className="nr-notice" role="note" data-testid="note-comments-truncated">
          评论较多，当前展示前几页；查看或回复全部评论请去飞书文档。
        </div>
      ) : null}

      <div className="nr-cmt-body">
        {loading && !comments ? (
          <div className="nr-state-card" role="status">正在读取飞书文档评论…</div>
        ) : error ? (
          <div className="nr-state-card is-err" role="alert" data-testid="note-comments-error">
            <p className="nr-state-tx">{error}</p>
            {looksLikeFeishuAuthError(error) ? (
              <div className="nf-cmd-box">
                <code className="nf-cmd">{loginCmd}</code>
                <button type="button" className="nf-copy-btn" onClick={handleCopyCmd}>
                  {copiedCmd ? <Check strokeWidth={1.7} aria-hidden="true" /> : <Copy strokeWidth={1.6} aria-hidden="true" />}
                  <span>{copiedCmd ? '已复制' : '复制'}</span>
                </button>
              </div>
            ) : null}
            <div className="nr-state-acts">
              <button type="button" className="btn sm pri" onClick={onRefresh}>重新读取</button>
              {docUrl ? (
                <a className="btn sm" href={docUrl} target="_blank" rel="noreferrer">去飞书打开</a>
              ) : null}
            </div>
          </div>
        ) : activeList.length === 0 ? (
          <div className="nr-state-card" data-testid="note-comments-empty">
            <p className="nr-state-tx">
              {tab === 'unresolved' ? '当前没有未解决评论。' : '当前没有已解决评论。'}
            </p>
            <p className="nf-hint">添加或回复飞书评论请直接切至「编辑」视图或去飞书文档操作。</p>
          </div>
        ) : (
          <div className="nr-cmt-list">
            {activeList.map((c: NoteDocComment) => {
              const checked: boolean = selectedIds.has(c.comment_id);
              return (
                <label
                  key={c.comment_id}
                  className={`nr-cmt-card${checked ? ' is-sel' : ''}`}
                  data-testid="note-comment-card"
                >
                  <div className="nr-cmt-top">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleSelect(c.comment_id)}
                      aria-label="勾选这条评论"
                    />
                    <span className="nr-cmt-time">
                      {c.whole ? '全文评论' : '划词评论'}
                      {c.updated_at ? ` · ${shortTime(c.updated_at)}` : ''}
                    </span>
                  </div>
                  {c.quote ? (
                    <blockquote className="nr-cmt-quote">{c.quote}</blockquote>
                  ) : null}
                  <div className="nr-cmt-tx">{c.text}</div>
                  {c.replies.length > 0 ? (
                    <div className="nr-cmt-replies">
                      {c.replies.map((r) => (
                        <div key={r.reply_id} className="nr-cmt-reply">
                          <span>{r.text}</span>
                          {r.created_at ? <span className="nr-cmt-rtime">{shortTime(r.created_at)}</span> : null}
                        </div>
                      ))}
                      {c.more_replies ? <div className="nf-hint">飞书文档中还有更多回复</div> : null}
                    </div>
                  ) : null}
                </label>
              );
            })}
          </div>
        )}
      </div>

      {activeList.length > 0 && (onInsertComposer || targetOptions.length > 0) ? (
        <div className="nr-cmt-foot">
          <div className="nr-cmt-foot-top">
            <button
              type="button"
              className="nf-opt-toggle"
              data-testid="note-comments-select-all"
              onClick={toggleSelectAllActive}
            >
              {allActiveSelected ? '取消全选' : `全选当前 ${activeList.length} 条`}
            </button>
            <span className="nf-hint">已选 {selectedComments.length} 条</span>
          </div>
          <div className="nr-cmt-foot-acts">
            {onInsertComposer ? (
              <button
                type="button"
                className="btn sm"
                data-testid="note-comments-insert"
                disabled={composerReadOnly || selectedComments.length === 0}
                onClick={handleInsert}
              >
                <CornerDownLeft strokeWidth={1.6} aria-hidden="true" />
                <span>填入输入框</span>
              </button>
            ) : null}
            {targetOptions.length > 0 && activeTarget ? (
              <>
                {targetOptions.length > 1 ? (
                  <select
                    className="nr-target-sel"
                    aria-label="选择发送对象"
                    data-testid="note-comments-target"
                    value={activeTarget.kind}
                    onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setTargetKind(e.target.value as NoteSendTargetKind)}
                  >
                    {targetOptions.map((opt: NoteSendTargetOption) => (
                      <option key={opt.kind} value={opt.kind}>{opt.label}</option>
                    ))}
                  </select>
                ) : null}
                <button
                  type="button"
                  className="btn sm pri"
                  data-testid="note-comments-send"
                  disabled={sending || selectedComments.length === 0}
                  onClick={() => void handleSend()}
                >
                  <Send strokeWidth={1.6} aria-hidden="true" />
                  <span>{sending ? '发送中…' : `发给 ${activeTarget.shortLabel}`}</span>
                </button>
              </>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
};
