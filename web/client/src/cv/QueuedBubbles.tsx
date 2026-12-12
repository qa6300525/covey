import React, { Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { AlertCircle, Check, ChevronDown, ChevronUp, Code2, Copy, CornerDownLeft, Maximize2, Minimize2, Paperclip, Pencil, RotateCw, Type, X } from 'lucide-react';
import { toast } from 'sonner';
import { ErrorBoundary } from 'react-error-boundary';
import type { OutboxRequest, OutboxView, QueueEditPayload, QueuedJobView, StopPayload, TurnView } from '@shared/api.interface';
import { Dialog, DialogContent, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { newOpId } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { copyText } from '@client/src/lib/clipboard';
import { localImagesOf, removePending, usePending, type LocalImage, type Pending, type PendingFile } from '@client/src/lib/conv-store';
import { isOverlayPhase, type PendingOp } from '@client/src/data/pendingOps';
import { sendOp, useTopicOverlayOps, useTrackedOp, type OpResult } from './sendOp';
import { AWAITING_CONFIRM_WORD, bubbleWords, opWords } from './opWords';
import { Md } from './Md';
import { SentImages, type DrawnImage } from './TurnImages';
import { BREAK_KEY, QUEUE_KEY, SEND_KEY, enterAction, lineBreak, listEnter, listIndent } from './composerText';
import { pref } from './lib';
import {
  buildQueuedEntries,
  buildQueuedRenderRows,
  openEditingSession,
  queuedStatusLabel,
  updateEditingDraft,
  type QueuedEditingSession,
  type QueuedEntry,
  type QueuedRenderRow,
} from './queuedState';
import type { EditHandle } from './RichText';
import './queuedBubbles.css';

export { cleanQueuedEscapes } from './queuedState';

const loadRich = (): Promise<typeof import('./RichText')> => import('./RichText');
const RichLazy = React.lazy(() => loadRich().then((m) => ({ default: m.RichText })));

const QUEUE_EDIT_MAX_CHARS = 20000;
const BUBBLE_FOLD_PX = 260;

const touchFirst = (): boolean =>
  typeof window !== 'undefined' && !!window.matchMedia?.('(hover: none) and (pointer: coarse)').matches;

const hasSelectionText = (): boolean => {
  if (typeof window === 'undefined') return false;
  return !!window.getSelection?.()?.toString().trim();
};

/** 排队气泡内原地展开、支持全屏放大的富文本/源码编辑器；草稿由父层编辑会话持有，离队时不卸载不丢失 */
const QueuedEditor: React.FC<{
  session: QueuedEditingSession;
  draft: string;
  onDraftChange: (v: string) => void;
  liveIndex: number;
  gone: boolean;
  saving: boolean;
  saveError: string;
  onSave: (text: string) => void;
  onCancel: () => void;
  onCopyToComposer?: (text: string) => void;
}> = ({ session, draft, onDraftChange, liveIndex, gone, saving, saveError, onSave, onCancel, onCopyToComposer }) => {
  const desktop: boolean = useIsDesktop();
  // 手机端直接弹出全屏编辑层，彻底避开底部浮动胶囊、滚动裁切和软键盘夹击
  const [expanded, setExpanded] = useState<boolean>(() => !desktop);
  const [source, setSource] = useState<boolean>(() => pref('composer_source', '0') === '1');
  const [richOnPhone, setRichOnPhone] = useState<boolean>(false);
  const [richBroken, setRichBroken] = useState<boolean>(false);
  const [richLive, setRichLive] = useState<boolean>(false);
  const richRef = useRef<EditHandle | null>(null);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const caretRef = useRef<{ start: number; end: number } | null>(null);

  const wantRich: boolean = !source && !richBroken && (desktop || richOnPhone);
  const useRich: boolean = wantRich && richLive;
  const sendOnEnter: boolean = !expanded && desktop && !touchFirst();
  const displayIndex: number = liveIndex >= 0 ? liveIndex : session.orderIndex;

  useEffect(() => {
    if (!desktop) setExpanded(true);
  }, [desktop]);

  useEffect(() => {
    if (!wantRich) setRichLive(false);
  }, [wantRich]);

  const focusEditor = useCallback((): void => {
    if (useRich) richRef.current?.focus();
    else {
      const el: HTMLTextAreaElement | null = areaRef.current;
      if (!el) return;
      el.focus();
      const end: number = el.value.length;
      el.setSelectionRange(end, end);
    }
  }, [useRich]);

  useEffect(() => {
    const raf: number = window.requestAnimationFrame(() => {
      focusEditor();
      if (!expanded) cardRef.current?.scrollIntoView({ block: 'nearest' });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [expanded, source, useRich, focusEditor]);

  useLayoutEffect(() => {
    const el: HTMLTextAreaElement | null = areaRef.current;
    if (!el || useRich) return;
    if (expanded) {
      el.style.height = '';
    } else {
      el.style.height = 'auto';
      el.style.height = `${Math.max(76, Math.min(280, el.scrollHeight))}px`;
    }
    const c = caretRef.current;
    if (c) {
      el.setSelectionRange(c.start, c.end);
      caretRef.current = null;
    }
  }, [draft, expanded, useRich]);

  const currentText = (): string => (useRich ? (richRef.current?.flush?.() ?? draft) : draft);
  const trimmedLen: number = draft.trim().length;
  const tooLong: boolean = trimmedLen > QUEUE_EDIT_MAX_CHARS;
  const canSave: boolean = !gone && !saving && !tooLong && (trimmedLen > 0 || session.hasAttachments);

  const triggerSave = (): void => {
    if (gone || saving) return;
    const latest: string = currentText();
    const clean: string = latest.trim();
    if (!clean && !session.hasAttachments) {
      toast.message('内容不能为空；如果不需要执行请点撤回');
      return;
    }
    if (clean.length > QUEUE_EDIT_MAX_CHARS) {
      toast.error(`内容超过 ${QUEUE_EDIT_MAX_CHARS} 字上限`);
      return;
    }
    if (clean === session.initialText.trim()) {
      onCancel();
      return;
    }
    onSave(clean);
  };

  const handleEscape = (): void => {
    if (saving) return;
    if (expanded && desktop) {
      setExpanded(false);
      return;
    }
    onCancel();
  };

  const onRichKey = (e: KeyboardEvent): boolean => {
    if (e.key === 'Escape') {
      e.preventDefault();
      handleEscape();
      return true;
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      triggerSave();
      return true;
    }
    return false;
  };

  const onTextareaKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      handleEscape();
      return;
    }
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      triggerSave();
      return;
    }
    const act = enterAction(e, sendOnEnter, false);
    if (act === 'send') {
      e.preventDefault();
      triggerSave();
      return;
    }
    const el: HTMLTextAreaElement = e.currentTarget;
    const start: number = el.selectionStart ?? draft.length;
    const end: number = el.selectionEnd ?? draft.length;
    if (act === 'break') {
      const next = listEnter(draft, start, end);
      if (next) {
        e.preventDefault();
        caretRef.current = { start: next.start, end: next.end };
        onDraftChange(next.value);
        return;
      }
      if (e.metaKey || e.ctrlKey) {
        e.preventDefault();
        const br = lineBreak(draft, start, end);
        caretRef.current = { start: br.start, end: br.end };
        onDraftChange(br.value);
      }
      return;
    }
    if (e.key === 'Tab') {
      const next = listIndent(draft, start, end, e.shiftKey);
      if (next) {
        e.preventDefault();
        caretRef.current = { start: next.start, end: next.end };
        onDraftChange(next.value);
      }
    }
  };

  const copyDraft = async (): Promise<void> => {
    const ok: boolean = await copyText(currentText(), { readonly: true });
    if (ok) toast.success('已复制编辑中的内容');
  };

  const moveToComposer = (): void => {
    if (!onCopyToComposer) return;
    onCopyToComposer(currentText());
    onCancel();
  };

  const titleText: string = session.totalAtOpen <= 1 && displayIndex === 0
    ? '正在修改 · 下一轮执行'
    : `正在修改 · 排队第 ${displayIndex + 1} 条`;

  const hintText: string = !desktop
    ? ''
    : expanded
      ? `${QUEUE_KEY} 保存 · ${SEND_KEY} 换行 · Esc 收回`
      : `${SEND_KEY} 保存 · ${BREAK_KEY} 换行 · Esc 取消`;

  const showCount: boolean = expanded || trimmedLen > 1200 || tooLong;

  const editorCard = (
    <div
      ref={cardRef}
      className={`qbe${expanded ? ' expanded' : ''}${gone ? ' gone' : ''}`}
      data-testid={expanded ? 'queued-editor-expanded' : 'queued-editor-inline'}
      onClick={(e: React.MouseEvent) => e.stopPropagation()}
    >
      <div className="qbe-hd">
        <span className="qbe-title">{titleText}</span>
        {showCount ? (
          <span className={`qbe-len${tooLong ? ' bad' : ''}`}>{trimmedLen} / {QUEUE_EDIT_MAX_CHARS}</span>
        ) : null}
        <span className="qbe-sp" />
        {desktop ? (
          <button
            type="button"
            className={`qbe-ic${source ? ' on' : ''}`}
            onClick={() => {
              const latest: string = currentText();
              onDraftChange(latest);
              setSource((v: boolean) => !v);
            }}
            aria-pressed={source}
            aria-label={source ? '切换到富文本预览' : '切换到 Markdown 源码'}
            title={source ? '切换到富文本预览' : '查看 Markdown 源码'}
            data-testid="queued-editor-source"
          >
            <Code2 aria-hidden="true" />
          </button>
        ) : (
          <button
            type="button"
            className={`qbe-ic${richOnPhone && !source ? ' on' : ''}`}
            onClick={() => {
              const latest: string = currentText();
              onDraftChange(latest);
              setSource(false);
              setRichOnPhone((v: boolean) => !v);
            }}
            aria-pressed={richOnPhone && !source}
            aria-label={richOnPhone ? '切换到纯文本输入' : '切换到富文本输入'}
            title={richOnPhone ? '纯文本输入' : '富文本预览输入'}
          >
            <Type aria-hidden="true" />
          </button>
        )}
        {desktop ? (
          <button
            type="button"
            className={`qbe-ic${expanded ? ' on' : ''}`}
            onClick={() => {
              onDraftChange(currentText());
              setExpanded((v: boolean) => !v);
            }}
            aria-pressed={expanded}
            aria-label={expanded ? '收回到气泡编辑' : '放大编辑'}
            title={expanded ? '收回到对话气泡（Esc）' : '放大编辑'}
            data-testid="queued-editor-expand"
          >
            {expanded ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
          </button>
        ) : null}
        {expanded ? (
          <button
            type="button"
            className="qbe-ic"
            onClick={onCancel}
            disabled={saving}
            aria-label="关闭编辑"
            title="放弃修改并关闭"
          >
            <X aria-hidden="true" />
          </button>
        ) : null}
      </div>

      {gone ? (
        <div className="qbe-alert warn" role="alert" data-testid="queued-editor-gone">
          <AlertCircle aria-hidden="true" />
          <div className="qbe-alert-body">
            <span>这条排队消息已经开始执行或被撤回，无法原地保存，你编辑的内容已保留。</span>
            <div className="qbe-alert-acts">
              <button type="button" className="qbe-mini" onClick={() => void copyDraft()}>
                <Copy aria-hidden="true" /> 复制内容
              </button>
              {onCopyToComposer ? (
                <button type="button" className="qbe-mini pri" onClick={moveToComposer}>
                  <CornerDownLeft aria-hidden="true" /> 填入输入框
                </button>
              ) : null}
              <button type="button" className="qbe-mini" onClick={onCancel}>关闭</button>
            </div>
          </div>
        </div>
      ) : saveError ? (
        <div className="qbe-alert bad" role="alert" data-testid="queued-editor-error">
          <AlertCircle aria-hidden="true" />
          <div className="qbe-alert-body">
            <span>{saveError}</span>
            {onCopyToComposer ? (
              <div className="qbe-alert-acts">
                <button type="button" className="qbe-mini" onClick={() => void copyDraft()}>
                  <Copy aria-hidden="true" /> 复制内容
                </button>
                <button type="button" className="qbe-mini" onClick={moveToComposer}>
                  <CornerDownLeft aria-hidden="true" /> 填入输入框
                </button>
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className="qbe-body">
        {useRich ? null : (
          <textarea
            ref={areaRef}
            className="qbe-ta"
            value={draft}
            onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => onDraftChange(e.target.value)}
            onKeyDown={onTextareaKeyDown}
            placeholder={session.hasAttachments ? '补充说明（可留空，原附件会自动保留）' : '修改排队发送的内容…'}
            aria-label="修改排队消息内容"
            disabled={saving}
            spellCheck={false}
          />
        )}
        {wantRich ? (
          <ErrorBoundary fallback={null} onError={() => { setRichBroken(true); setRichLive(false); }}>
            <Suspense fallback={null}>
              <RichLazy
                ref={richRef}
                value={draft}
                onChange={onDraftChange}
                placeholder={session.hasAttachments ? '补充说明（可留空，原附件会自动保留）' : '修改排队发送的内容…'}
                onSubmit={() => triggerSave()}
                sendOnEnter={sendOnEnter}
                modQueue={false}
                onFiles={() => undefined}
                onKey={onRichKey}
                className={expanded ? 'qbe-rich big' : 'qbe-rich'}
                hidden={!richLive}
                onShown={() => setRichLive(true)}
              />
            </Suspense>
          </ErrorBoundary>
        ) : null}
      </div>

      {session.attachments.length ? (
        <div className="qbe-atts">
          <Paperclip aria-hidden="true" />
          <span>已保留原附件：{session.attachments.map((a: string) => a.replace(/^附件[：:]\s*/u, '')).join('；')}</span>
        </div>
      ) : null}

      <div className="qbe-foot">
        {hintText ? <span className="qbe-hint">{hintText}</span> : <span className="qbe-sp" />}
        <div className="qbe-btns">
          <button type="button" className="qbe-btn" onClick={onCancel} disabled={saving}>
            取消
          </button>
          <button
            type="button"
            className="qbe-btn pri"
            onClick={triggerSave}
            disabled={!canSave}
            data-testid="queued-editor-save"
          >
            <Check aria-hidden="true" />
            <span>{saving ? '保存中…' : '保存'}</span>
          </button>
        </div>
      </div>
    </div>
  );

  if (expanded) {
    const closeExpanded = (): void => {
      if (saving) return;
      if (desktop) setExpanded(false);
      else onCancel();
    };
    return (
      <>
        <RouteCloseGuard open onClose={closeExpanded} />
        <Dialog
          open
          onOpenChange={(next) => {
            if (!next) closeExpanded();
          }}
        >
          {desktop ? (
            <DialogContent
              title="放大编辑排队消息"
              hideHeader
              noPadding
              size="lg"
              className="qbe-dialog"
              backdropClassName="qbe-scrim"
              aria-label="放大编辑排队消息"
            >
              {editorCard}
            </DialogContent>
          ) : (
            <DialogFullscreenContent
              title="放大编辑排队消息"
              zLayer="modal"
              className="qbe-dialog-full"
              backdropClassName="qbe-scrim"
              aria-label="放大编辑排队消息"
            >
              {editorCard}
            </DialogFullscreenContent>
          )}
        </Dialog>
      </>
    );
  }
  return editorCard;
};

/** 单条待执行气泡（统一承载乐观发送中与服务端已确认两种状态，保持同一 React key 与 DOM 节点原地升级不闪跳） */
const QueuedBubbleCard: React.FC<{
  entry: QueuedEntry;
  totalShown: number;
  outboxRow: OutboxView | undefined;
  canEdit: boolean;
  canWithdraw: boolean;
  withdrawing: boolean;
  awaitingEdit: boolean;
  editing: boolean;
  onStartEdit: () => void;
  onWithdraw: () => void;
  onClosePending: () => void;
  onResendPending?: () => void;
  onRestorePending?: () => void;
}> = ({ entry, totalShown, outboxRow, canEdit, canWithdraw, withdrawing, awaitingEdit, editing, onStartEdit, onWithdraw, onClosePending, onResendPending, onRestorePending }) => {
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const [overflow, setOverflow] = useState<boolean>(false);
  const [opened, setOpened] = useState<boolean>(false);
  const job: QueuedJobView | null = entry.kind === 'job' ? entry.job : null;
  const isJob: boolean = job !== null;
  const pendingItem: Pending | null = entry.kind === 'pending' ? entry.pending : null;
  const tr = useTrackedOp(pendingItem?.id);
  const pendingWords = pendingItem ? bubbleWords(pendingItem, outboxRow, tr) : null;
  const failed: boolean = pendingWords?.tone === 'bad';
  const localImgs: LocalImage[] = pendingItem ? localImagesOf(pendingItem.files) : [];
  const imgs: DrawnImage[] = localImgs.length
    ? localImgs
    : (pendingItem?.reuseImages ?? []).map((id: string): DrawnImage => ({ id, kind: 'sent' }));

  const bodySigText: string = job ? job.text : (pendingItem?.text ?? '');
  const bodySigAtt: number = job ? (job.attachments?.length ?? 0) : (pendingItem?.files?.length ?? 0);

  useLayoutEffect(() => {
    const el: HTMLDivElement | null = bodyRef.current;
    if (!el || !isJob) {
      setOverflow(false);
      return;
    }
    setOverflow(el.scrollHeight > BUBBLE_FOLD_PX);
  }, [isJob, bodySigText, bodySigAtt]);

  const editable: boolean = !!job && canEdit && !job.truncated && !withdrawing && !editing;
  const pendingAwaiting: boolean = !!pendingWords && pendingWords.text === AWAITING_CONFIRM_WORD;
  const baseLabel: string = queuedStatusLabel(entry.index, totalShown);
  const statusLabel: string = failed && pendingWords
    ? pendingWords.text
    : pendingAwaiting || awaitingEdit
      ? `${baseLabel} · ${AWAITING_CONFIRM_WORD}`
      : baseLabel;
  const statusTitle: string | undefined = pendingAwaiting
    ? pendingWords?.title || undefined
    : awaitingEdit
      ? opWords('timeout')
      : undefined;

  const onBubbleClick = (e: React.MouseEvent<HTMLDivElement>): void => {
    if (!editable || hasSelectionText()) return;
    const target = e.target as HTMLElement | null;
    if (target?.closest('a, button')) return;
    onStartEdit();
  };

  return (
    <div
      className={`qb-wrap${isJob ? '' : ' pending'}${entry.index === 0 ? ' first' : ' later'}${failed ? ' bad' : ''}`}
      data-testid={job ? `queued-job-${job.job_id}` : 'queued-pending-bubble'}
    >
      <div
        className={`qb-bubble${editable ? ' editable' : ''}${overflow && !opened ? ' folded' : ''}`}
        onClick={onBubbleClick}
        title={editable ? '点击修改这条排队消息' : undefined}
      >
        <div ref={bodyRef} className="qb-body">
          {job ? (
            job.body_empty && job.attachments?.length ? (
              <div className="um-files">
                {job.attachments.map((att: string, i: number) => (
                  <span className="um-file" key={`${i}-${att}`}>
                    <Paperclip aria-hidden="true" /> {att}
                  </span>
                ))}
              </div>
            ) : (
              <>
                <Md body={job.text} said />
                {job.attachments?.length ? (
                  <div className="um-files">
                    {job.attachments.map((att: string, i: number) => (
                      <span className="um-file" key={`${i}-${att}`}>
                        <Paperclip aria-hidden="true" /> {att}
                      </span>
                    ))}
                  </div>
                ) : null}
              </>
            )
          ) : pendingItem ? (
            <>
              {pendingItem.text ? <Md body={pendingItem.text} said /> : null}
              {pendingItem.files?.some((f: PendingFile) => !f.src) ? (
                <div className="um-files">
                  {pendingItem.files.filter((f: PendingFile) => !f.src).map((f: PendingFile, i: number) => (
                    <span className="um-file" key={`${i}-${f.name}`}>
                      <Paperclip aria-hidden="true" /> {f.name}
                    </span>
                  ))}
                </div>
              ) : null}
            </>
          ) : null}
        </div>
        {imgs.length ? <SentImages images={imgs} /> : null}
        {overflow ? (
          <button
            type="button"
            className="qb-more"
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              setOpened((v: boolean) => !v);
            }}
            aria-expanded={opened}
          >
            {opened ? <><ChevronUp aria-hidden="true" /> 收起</> : <><ChevronDown aria-hidden="true" /> 展开全文</>}
          </button>
        ) : null}
      </div>
      <div className="qb-meta">
        <span className={`qb-st${failed ? ' bad' : ''}`} role={failed ? 'alert' : undefined} title={statusTitle}>
          {!failed ? <i className="qb-dot" aria-hidden="true" /> : null}
          <span>{statusLabel}</span>
        </span>
        {job && canEdit && job.truncated ? (
          <span className="qb-note" title="正文超出 4000 字同步上限，暂仅支持撤回重发">超长仅可撤回</span>
        ) : null}
        {job && canEdit && !job.truncated ? (
          <button
            type="button"
            className="qb-act"
            disabled={withdrawing}
            onClick={onStartEdit}
            aria-label={`修改第 ${entry.index + 1} 条排队消息`}
            data-testid={`queued-edit-${job.job_id}`}
          >
            <Pencil aria-hidden="true" />
            <span>修改</span>
          </button>
        ) : null}
        {job && canWithdraw ? (
          <button
            type="button"
            className="qb-act del"
            disabled={withdrawing}
            onClick={onWithdraw}
            aria-label={`撤回第 ${entry.index + 1} 条排队消息`}
            data-testid={`queued-withdraw-${job.job_id}`}
          >
            <span>{withdrawing ? '撤回中…' : '撤回'}</span>
          </button>
        ) : null}
        {failed && onResendPending ? (
          <button type="button" className="qb-act" onClick={onResendPending} data-testid="pending-resend-new">
            <RotateCw aria-hidden="true" />
            <span>按新一轮发送</span>
          </button>
        ) : null}
        {failed && onRestorePending ? (
          <button type="button" className="qb-act" onClick={onRestorePending} data-testid="pending-restore-draft">
            <CornerDownLeft aria-hidden="true" />
            <span>放回输入框</span>
          </button>
        ) : null}
        {failed ? (
          <button type="button" className="qb-act del" aria-label="关闭" onClick={onClosePending}>
            <X aria-hidden="true" />
          </button>
        ) : null}
      </div>
    </div>
  );
};

/** 对话区底部的待执行气泡列表（方案 A）：直接落在当前运行轮次之后，开跑时原地转正为正式用户气泡 */
export const QueuedBubbles: React.FC<{
  topicKey: string;
  jobs: readonly QueuedJobView[];
  total?: number;
  outbox: readonly OutboxView[];
  queueBubbleOn: boolean;
  roomLead?: boolean;
  turns?: readonly TurnView[];
  canWithdraw: boolean;
  canEdit: boolean;
  onCopyToComposer?: (text: string) => void;
  onEditingChange?: (editing: boolean) => void;
  onResendPending?: (p: Pending) => void;
  onRestorePending?: (p: Pending) => void;
}> = React.memo(function QueuedBubbles({
  topicKey,
  jobs,
  total: serverTotal,
  outbox,
  queueBubbleOn,
  roomLead = false,
  turns,
  canWithdraw,
  canEdit,
  onCopyToComposer,
  onEditingChange,
  onResendPending,
  onRestorePending,
}) {
  const qc: QueryClient = useQueryClient();
  const pending: Pending[] = usePending(topicKey);
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  const [editing, setEditing] = useState<QueuedEditingSession | null>(null);
  const [saving, setSaving] = useState<boolean>(false);
  const [saveError, setSaveError] = useState<string>('');
  const alive = useRef<boolean>(true);
  const editingOpen: boolean = !!editing;

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  useEffect(() => {
    onEditingChange?.(editingOpen);
  }, [editingOpen, onEditingChange]);

  useEffect(() => () => {
    onEditingChange?.(false);
  }, [onEditingChange]);

  // 切换话题时清空本页编辑态
  useEffect(() => {
    setEditing(null);
    setSaving(false);
    setSaveError('');
  }, [topicKey]);

  const entries: QueuedEntry[] = buildQueuedEntries(jobs, pending, queueBubbleOn, turns ?? [], roomLead);

  const activeDropIds = new Set<string>();
  let awaitingDropCount = 0;
  const awaitingEditIds = new Set<string>();
  for (const op of topicOps) {
    if (!isOverlayPhase(op.phase)) continue;
    if (op.intent.type === 'queue_drop') {
      activeDropIds.add(op.intent.jobId);
      if (op.phase === 'awaiting_confirm') awaitingDropCount += 1;
    } else if (op.intent.type === 'queue_edit' && op.phase === 'awaiting_confirm') {
      awaitingEditIds.add(op.intent.jobId);
    }
  }
  const busyFromOutbox = new Set<string>(
    outbox
      .filter((o: OutboxView) => o.kind === 'stop' && o.state === 'new' && typeof o.payload?.job_id === 'string' && o.payload.job_id)
      .map((o: OutboxView) => String(o.payload.job_id)),
  );

  const withdraw = (job: QueuedJobView): void => {
    if (activeDropIds.has(job.job_id) || busyFromOutbox.has(job.job_id)) return;
    const id: string = newOpId();
    const body: OutboxRequest = {
      op_id: id,
      kind: 'stop',
      topic_key: topicKey,
      payload: { job_id: job.job_id, ...(roomLead ? { room: true } : {}) } satisfies StopPayload,
    };
    // 不随卡片隐藏中断回执跟踪：卡片已通过 pendingOps 乐观收起，仅在失败时撤回并提示
    void sendOp(body, qc).then(async (r: OpResult) => {
      if (r.phase === 'unsent') {
        toast.error(opWords('unsent', r.message));
      } else if (r.phase === 'timeout') {
        toast.message(`${AWAITING_CONFIRM_WORD}：撤回请求留在发件箱里，Covey 收到后会处理`);
      } else if (r.phase === 'failed') {
        toast.error(opWords('failed', r.message));
      } else if (r.phase === 'done') {
        await r.settled;
      }
    });
  };

  const startEdit = (job: QueuedJobView, entryKey: string, index: number, totalShown: number): void => {
    setSaveError('');
    setSaving(false);
    setEditing(openEditingSession(job, entryKey, index, totalShown));
  };

  const handleDraftChange = useCallback((nextDraft: string): void => {
    setEditing((cur: QueuedEditingSession | null) => updateEditingDraft(cur, nextDraft));
  }, []);

  const submitEdit = (nextText: string): void => {
    if (!editing) return;
    const targetId: string = editing.jobId;
    const body: OutboxRequest = {
      op_id: newOpId(),
      kind: 'queue_edit',
      topic_key: topicKey,
      payload: { job_id: targetId, text: nextText, ...(roomLead ? { room: true } : {}) } satisfies QueueEditPayload,
    };
    // sendOp 会同步写入 pendingOps 乐观态；立刻关掉编辑框让修改立现气泡，失败时自动回滚并提示
    const req: Promise<OpResult> = sendOp(body, qc);
    setSaving(false);
    setSaveError('');
    setEditing(null);
    void req.then(async (r: OpResult) => {
      if (r.phase === 'done') {
        await r.settled;
        return;
      }
      if (r.phase === 'timeout') {
        toast.message(`${AWAITING_CONFIRM_WORD}：修改留在发件箱里，Covey 收到后会生效`);
        return;
      }
      toast.error(opWords(r.phase === 'unsent' ? 'unsent' : 'failed', r.message));
    });
  };

  const shownCount: number = entries.length;
  if (!shownCount && !editing && awaitingDropCount === 0) return null;

  const extraCount: number = serverTotal && serverTotal > jobs.length ? serverTotal - jobs.length : 0;
  const renderRows: QueuedRenderRow[] = buildQueuedRenderRows(entries, editing, saving);

  return (
    <div className="qb-list" role="region" aria-label="排队中的消息" data-testid="queued-bubbles">
      {renderRows.map((row: QueuedRenderRow) => {
        if (row.kind === 'editor' && editing) {
          return (
            <div
              className={`qb-wrap editing${row.liveIndex <= 0 ? ' first' : ' later'}`}
              key={row.key}
              data-testid={`queued-job-${row.jobId}`}
            >
              <QueuedEditor
                session={editing}
                draft={editing.draft}
                onDraftChange={handleDraftChange}
                liveIndex={row.liveIndex}
                gone={row.gone}
                saving={saving && !row.gone}
                saveError={saveError}
                onSave={submitEdit}
                onCancel={() => { setEditing(null); setSaveError(''); }}
                onCopyToComposer={onCopyToComposer}
              />
            </div>
          );
        }
        if (row.kind !== 'card') return null;
        const entry: QueuedEntry = row.entry;
        const pendingId: string = entry.kind === 'pending' ? entry.pending.id : '';
        return (
          <QueuedBubbleCard
            key={entry.key}
            entry={entry}
            totalShown={shownCount}
            outboxRow={pendingId ? outbox.find((o: OutboxView) => o.op_id === pendingId) : undefined}
            canEdit={canEdit}
            canWithdraw={canWithdraw}
            withdrawing={entry.kind === 'job' && (activeDropIds.has(entry.job.job_id) || busyFromOutbox.has(entry.job.job_id))}
            awaitingEdit={entry.kind === 'job' && awaitingEditIds.has(entry.job.job_id)}
            editing={!!editing}
            onStartEdit={() => { if (entry.kind === 'job') startEdit(entry.job, entry.key, entry.index, shownCount); }}
            onWithdraw={() => { if (entry.kind === 'job') withdraw(entry.job); }}
            onClosePending={() => { if (entry.kind === 'pending') removePending(topicKey, [entry.pending.id]); }}
            onResendPending={entry.kind === 'pending' && onResendPending ? () => onResendPending(entry.pending) : undefined}
            onRestorePending={entry.kind === 'pending' && onRestorePending ? () => onRestorePending(entry.pending) : undefined}
          />
        );
      })}
      {awaitingDropCount > 0 ? (
        <div className="qb-overflow" role="status" title={opWords('timeout')} data-testid="queued-drop-awaiting">
          撤回排队消息 · {AWAITING_CONFIRM_WORD}
        </div>
      ) : null}
      {extraCount > 0 ? (
        <div className="qb-overflow" data-testid="queued-overflow">还有 {extraCount} 条排队消息排在后面</div>
      ) : null}
    </div>
  );
});
