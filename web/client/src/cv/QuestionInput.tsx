import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Code2, FileText, Maximize2, Minimize2, MoreHorizontal, OctagonX, Paperclip, RotateCw, X } from 'lucide-react';
import { UPLOAD_MAX_FILES } from '@shared/api.interface';
import { blobOf, type Attachment } from './attachments';
import { fmtSize, isTouchOnly, listEnter, listIndent, NEWLINE_KEY, SEND_KEY, type TextEdit } from './composerText';
import { questionEditorEnterAction } from './questionWait';
import './question-input.css';

function mergeRefs<T>(a: React.MutableRefObject<T | null>, b?: React.Ref<T>): (node: T | null) => void {
  return (node: T | null) => {
    a.current = node;
    if (!b) return;
    if (typeof b === 'function') b(node);
    else (b as React.MutableRefObject<T | null>).current = node;
  };
}

/**
 * 卡内原生输入容器（UI-B1）：
 * - 单题自由作答、“都不合适，自己写”、补充说明统一复用；
 * - 支持列表续行与缩进、粘贴图片/文件、选文件、源码等宽与放大编辑；
 * - 聚焦/输入时回调 onTypingChange，保证多题 180ms 自动跳下题绝不打断输入。
 */
export const QuestionEditor: React.FC<{
  value: string;
  onChange: (next: string) => void;
  placeholder: string;
  ariaLabel: string;
  disabled?: boolean;
  missing?: boolean;
  desktop: boolean;
  canAttach: boolean;
  attCount?: number;
  attChips?: React.ReactNode;
  drag?: boolean;
  onPickFiles?: () => void;
  onFilePaste?: (e: React.ClipboardEvent<HTMLTextAreaElement>) => void;
  onSubmit?: () => void;
  canSubmit?: boolean;
  onTypingChange?: (typing: boolean) => void;
  inputRef?: React.Ref<HTMLTextAreaElement>;
  testId?: string;
}> = ({
  value,
  onChange,
  placeholder,
  ariaLabel,
  disabled = false,
  missing = false,
  desktop,
  canAttach,
  attCount = 0,
  attChips,
  drag = false,
  onPickFiles,
  onFilePaste,
  onSubmit,
  canSubmit = false,
  onTypingChange,
  inputRef,
  testId = 'question-editor',
}) => {
  const localRef = useRef<HTMLTextAreaElement | null>(null);
  const caretRef = useRef<{ start: number; end: number } | null>(null);
  const [source, setSource] = useState<boolean>(false);
  const [expanded, setExpanded] = useState<boolean>(false);

  useLayoutEffect(() => {
    const pos = caretRef.current;
    const el = localRef.current;
    if (!pos || !el) return;
    caretRef.current = null;
    el.setSelectionRange(pos.start, pos.end);
  }, [value]);

  useLayoutEffect(() => {
    const el = localRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight}px`;
  }, [value, expanded]);

  const applyEdit = (edit: TextEdit): void => {
    caretRef.current = { start: edit.start, end: edit.end };
    onChange(edit.value);
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    if (canAttach && onFilePaste && (e.clipboardData?.files?.length ?? 0) > 0) {
      onFilePaste(e);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (disabled) return;
    const native = e.nativeEvent as KeyboardEvent;
    if (e.key === 'Escape' && expanded && !native.isComposing && native.keyCode !== 229) {
      e.preventDefault();
      setExpanded(false);
      return;
    }
    if (e.key === 'Tab' && !native.isComposing && native.keyCode !== 229) {
      const el = e.currentTarget;
      const edit = listIndent(el.value, el.selectionStart ?? 0, el.selectionEnd ?? 0, e.shiftKey);
      if (edit) {
        e.preventDefault();
        applyEdit(edit);
      }
      return;
    }
    const action = questionEditorEnterAction({
      desktop,
      touchOnly: isTouchOnly(),
      expanded,
      value: e.currentTarget.value,
      key: e.key,
      shiftKey: e.shiftKey,
      metaKey: e.metaKey,
      ctrlKey: e.ctrlKey,
      altKey: e.altKey,
      isComposing: native.isComposing,
      keyCode: native.keyCode,
    });
    if (action === 'submit') {
      e.preventDefault();
      if (canSubmit && onSubmit) onSubmit();
      return;
    }
    if (action === 'newline' && !e.shiftKey && !e.metaKey && !e.ctrlKey) {
      const el = e.currentTarget;
      const edit = listEnter(el.value, el.selectionStart ?? 0, el.selectionEnd ?? 0);
      if (edit) {
        e.preventDefault();
        applyEdit(edit);
      }
    }
  };

  const hint: string = expanded || value.includes('\n')
    ? `${NEWLINE_KEY} 提交 · Shift+Enter 换行`
    : `${SEND_KEY} 提交 · Shift+Enter 换行`;

  return (
    <div
      className={`q-ed${missing ? ' is-missing' : ''}${drag ? ' is-drag' : ''}${disabled ? ' is-disabled' : ''}${source ? ' is-source' : ''}${expanded ? ' is-expanded' : ''}`}
      data-testid={testId}
    >
      {attChips}
      <textarea
        ref={mergeRefs(localRef, inputRef)}
        className="q-ed-ta"
        rows={expanded ? 5 : 2}
        disabled={disabled}
        value={value}
        placeholder={placeholder}
        aria-label={ariaLabel}
        onFocus={() => onTypingChange?.(true)}
        onBlur={() => onTypingChange?.(false)}
        onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
        onPaste={handlePaste}
        onKeyDown={handleKeyDown}
      />
      <div className="q-ed-bar">
        {canAttach && onPickFiles ? (
          <button
            type="button"
            className="q-ed-btn"
            disabled={disabled || attCount >= UPLOAD_MAX_FILES}
            data-testid="question-attach-btn"
            title={attCount >= UPLOAD_MAX_FILES ? `最多 ${UPLOAD_MAX_FILES} 个附件` : '添加图片或文件（也支持粘贴或拖入）'}
            onClick={onPickFiles}
          >
            <Paperclip aria-hidden="true" />
            <span>{attCount > 0 ? `附件 (${attCount})` : '图片 / 文件'}</span>
          </button>
        ) : null}
        {desktop ? (
          <>
            <button
              type="button"
              className={`q-ed-btn${source ? ' is-on' : ''}`}
              disabled={disabled}
              aria-pressed={source}
              title="等宽源码编辑"
              onClick={() => setSource((v: boolean) => !v)}
            >
              <Code2 aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`q-ed-btn${expanded ? ' is-on' : ''}`}
              disabled={disabled}
              aria-pressed={expanded}
              title={expanded ? '还原高度 (Esc)' : '放大编辑框'}
              onClick={() => setExpanded((v: boolean) => !v)}
            >
              {expanded ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
            </button>
            <span className="q-ed-hint">{hint}</span>
          </>
        ) : null}
      </div>
    </div>
  );
};

/** 附件大图预览：支持原文件 blob 或缩略图降级 */
const AttachmentPreviewModal: React.FC<{ att: Attachment; onClose: () => void }> = ({ att, onClose }) => {
  const [url, setUrl] = useState<string>('');
  useEffect(() => {
    const f: File | undefined = blobOf(att.key);
    if (!f) {
      setUrl(att.thumb ?? '');
      return undefined;
    }
    const u: string = URL.createObjectURL(f);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [att]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  if (!url || typeof document === 'undefined') return null;
  return createPortal(
    <div className="cv-q-lb" role="dialog" aria-label={att.name} onClick={onClose}>
      <img src={url} alt={att.name} className="cv-q-lb-img" onClick={(e) => e.stopPropagation()} />
      <button type="button" className="cv-q-lb-x" aria-label="关闭预览" onClick={onClose}>
        <X />
      </button>
    </div>,
    document.body,
  );
};

/** 问题卡统一附件芯片条：缩略图失效/离线自动降级为文件名 chip，支持进度条、重传与删除 */
export const QuestionAttachmentStrip: React.FC<{
  items: Attachment[];
  disabled?: boolean;
  onRemove: (key: string) => void;
  onRetry: (key: string) => void;
  standalone?: boolean;
}> = ({ items, disabled = false, onRemove, onRetry, standalone = false }) => {
  const [preview, setPreview] = useState<Attachment | null>(null);
  const [brokenThumbs, setBrokenThumbs] = useState<Record<string, boolean>>({});
  if (!items.length) return null;
  return (
    <>
      <div className={standalone ? 'q-att-standalone q-att-row' : 'q-att-row'} data-testid="question-attachments">
        {items.map((a: Attachment) => {
          const showThumb: boolean = Boolean(a.image && a.thumb && !brokenThumbs[a.key]);
          const sub: string = a.phase === 'uploading'
            ? `上传中 ${Math.round(a.progress * 100)}%`
            : a.phase === 'failed'
              ? '上传失败'
              : fmtSize(a.size);
          return (
            <div
              key={a.key}
              className={`q-att-chip${a.phase === 'failed' ? ' is-failed' : ''}`}
              title={a.error ? `${a.name}：${a.error}` : a.name}
              data-testid="question-attachment-chip"
            >
              <button
                type="button"
                className="q-att-open"
                onClick={() => {
                  if (a.image && (blobOf(a.key) || a.thumb)) setPreview(a);
                }}
                aria-label={`查看 ${a.name}`}
              >
                {showThumb ? (
                  <img
                    src={a.thumb}
                    alt=""
                    className="q-att-thumb"
                    onError={() => setBrokenThumbs((prev) => ({ ...prev, [a.key]: true }))}
                  />
                ) : (
                  <span className="q-att-ficon" aria-hidden="true">
                    <FileText />
                  </span>
                )}
                <span className="q-att-meta">
                  <span className="q-att-name">{a.name}</span>
                  <span className="q-att-sub">{sub}</span>
                </span>
              </button>
              {a.phase === 'failed' && !disabled ? (
                <button
                  type="button"
                  className="q-att-act"
                  aria-label={`重传 ${a.name}`}
                  title="重传"
                  onClick={() => onRetry(a.key)}
                >
                  <RotateCw />
                </button>
              ) : null}
              {!disabled ? (
                <button
                  type="button"
                  className="q-att-act"
                  aria-label={`删除 ${a.name}`}
                  title="删除"
                  onClick={() => onRemove(a.key)}
                >
                  <X />
                </button>
              ) : null}
              {a.phase === 'uploading' ? (
                <span className="q-att-bar" style={{ width: `${Math.round(a.progress * 100)}%` }} />
              ) : null}
            </div>
          );
        })}
      </div>
      {preview ? <AttachmentPreviewModal att={preview} onClose={() => setPreview(null)} /> : null}
    </>
  );
};

/** 动作栏右侧 ⋯ 更多菜单：收起高危“停止话题”并就地二次确认，防误触 */
export const QuestionMoreMenu: React.FC<{
  disabled: boolean;
  stopPending: boolean;
  onStop: () => void;
}> = ({ disabled, stopPending, onStop }) => {
  const [open, setOpen] = useState<boolean>(false);
  const [confirming, setConfirming] = useState<boolean>(false);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e: PointerEvent): void => {
      if (wrapRef.current && e.target instanceof Node && !wrapRef.current.contains(e.target)) {
        setOpen(false);
        setConfirming(false);
      }
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        setOpen(false);
        setConfirming(false);
      }
    };
    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown, true);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div className="q-more-wrap" ref={wrapRef}>
      <button
        type="button"
        className="q-more-btn"
        disabled={disabled}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="更多操作"
        title="更多操作"
        data-testid="question-more-btn"
        onClick={() => {
          setOpen((v: boolean) => !v);
          setConfirming(false);
        }}
      >
        <MoreHorizontal aria-hidden="true" />
      </button>
      {open ? (
        <div className="q-more-pop" role={confirming ? 'alertdialog' : 'menu'} aria-label={confirming ? '确认停止' : '更多操作'}>
          {confirming ? (
            <div className="q-more-confirm">
              <div className="q-more-confirm-t">停止这个话题？待答任务会结束。</div>
              <div className="q-more-confirm-acts">
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => {
                    setConfirming(false);
                    setOpen(false);
                  }}
                >
                  取消
                </button>
                <button
                  type="button"
                  className="btn sm danger"
                  disabled={stopPending}
                  data-testid="question-confirm-stop"
                  onClick={() => {
                    setConfirming(false);
                    setOpen(false);
                    onStop();
                  }}
                >
                  确定停止
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              role="menuitem"
              className="q-more-item is-danger"
              disabled={disabled}
              data-testid="question-more-stop"
              onClick={() => setConfirming(true)}
            >
              <OctagonX aria-hidden="true" />
              <span>停止这个话题</span>
            </button>
          )}
        </div>
      ) : null}
    </div>
  );
};
