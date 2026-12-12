import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Code2, Maximize2, Minimize2, MoreHorizontal, OctagonX, Paperclip } from 'lucide-react';
import { UPLOAD_MAX_FILES } from '@shared/api.interface';
import {
  BREAK_KEY,
  QUEUE_KEY,
  SEND_KEY,
  applyTextPaste,
  htmlLinksToMarkdown,
  lineBreak,
  listEnter,
  listIndent,
  type TextEdit,
} from './composerText';
import { questionEditorEnterAction } from './questionForm';

function mergeRefs<T>(a: React.MutableRefObject<T | null>, b?: React.Ref<T>): (node: T | null) => void {
  return (node: T | null) => {
    a.current = node;
    if (!b) return;
    if (typeof b === 'function') b(node);
    else (b as React.MutableRefObject<T | null>).current = node;
  };
}

/**
 * 问题卡卡内原生输入容器：
 * - 单题自由输入、“都不合适，自己写”、折叠补充说明统一复用；
 * - 支持图片与文件选取、粘贴截图、粘贴富链接转 Markdown、列表续行与缩进、等宽源码态与放大编辑；
 * - 桌面端单行 Enter 提交、多行或放大态 ⌘/Ctrl+Enter 提交、Shift+Enter 换行，保护中文输入法组字。
 */
export const QuestionEditor: React.FC<{
  value: string;
  onChange: (next: string) => void;
  placeholder: string;
  ariaLabel: string;
  disabled?: boolean;
  missing?: boolean;
  compact?: boolean;
  desktop: boolean;
  canAttach: boolean;
  attCount?: number;
  attChips?: React.ReactNode;
  drag?: boolean;
  onPickFiles?: () => void;
  onFilePaste?: (e: React.ClipboardEvent<HTMLTextAreaElement>) => void;
  onSubmit?: () => void;
  canSubmit?: boolean;
  inputRef?: React.Ref<HTMLTextAreaElement>;
  testId?: string;
}> = ({
  value,
  onChange,
  placeholder,
  ariaLabel,
  disabled = false,
  missing = false,
  compact = false,
  desktop,
  canAttach,
  attCount = 0,
  attChips,
  drag = false,
  onPickFiles,
  onFilePaste,
  onSubmit,
  canSubmit = false,
  inputRef,
  testId = 'question-editor',
}) => {
  const localRef = useRef<HTMLTextAreaElement | null>(null);
  const caretRef = useRef<{ start: number; end: number } | null>(null);
  const [source, setSource] = useState<boolean>(false);
  const [expanded, setExpanded] = useState<boolean>(false);

  // 列表续行、缩进或富链接粘贴后同步还原光标位置
  useLayoutEffect(() => {
    const pos = caretRef.current;
    const el = localRef.current;
    if (!pos || !el) return;
    caretRef.current = null;
    el.setSelectionRange(pos.start, pos.end);
  }, [value]);

  // 随内容自动调整高度（上限交给 CSS max-height 约束，避免抢占整屏）
  useLayoutEffect(() => {
    const el = localRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight}px`;
  }, [value, expanded, compact]);

  const applyEdit = (edit: TextEdit): void => {
    caretRef.current = { start: edit.start, end: edit.end };
    onChange(edit.value);
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    if (canAttach && onFilePaste && (e.clipboardData?.files?.length ?? 0) > 0) {
      onFilePaste(e);
      return;
    }
    const html: string = e.clipboardData?.getData('text/html') ?? '';
    const plain: string = e.clipboardData?.getData('text/plain') ?? '';
    const md: string | null = htmlLinksToMarkdown(html, plain);
    if (md === null) return;
    e.preventDefault();
    const el = e.currentTarget;
    const start: number = el.selectionStart ?? el.value.length;
    const end: number = el.selectionEnd ?? start;
    applyEdit(applyTextPaste(el.value, start, end, md));
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (disabled) return;
    const native = e.nativeEvent as KeyboardEvent;
    if (e.key === 'Escape' && expanded && !native.isComposing && native.keyCode !== 229) {
      e.preventDefault();
      setExpanded(false);
      return;
    }
    if (e.key === 'Tab' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const el = e.currentTarget;
      const start: number = el.selectionStart ?? 0;
      const end: number = el.selectionEnd ?? start;
      const edited: TextEdit | null = listIndent(el.value, start, end, e.shiftKey);
      if (edited) {
        e.preventDefault();
        applyEdit(edited);
      }
      return;
    }
    const action = questionEditorEnterAction(
      {
        key: e.key,
        shiftKey: e.shiftKey,
        ctrlKey: e.ctrlKey,
        metaKey: e.metaKey,
        altKey: e.altKey,
        isComposing: native.isComposing,
        keyCode: native.keyCode,
      },
      { desktop, expanded, multiLine: value.includes('\n') },
    );
    if (!action) return;
    if (action === 'submit') {
      e.preventDefault();
      if (onSubmit && (canSubmit || !disabled)) onSubmit();
      return;
    }
    const el = e.currentTarget;
    const start: number = el.selectionStart ?? el.value.length;
    const end: number = el.selectionEnd ?? start;
    const listEdit: TextEdit | null = listEnter(el.value, start, end);
    if (listEdit) {
      e.preventDefault();
      applyEdit(listEdit);
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) {
      e.preventDefault();
      applyEdit(lineBreak(el.value, start, end));
    }
  };

  const multiLine: boolean = value.includes('\n');
  const hint: string = expanded || multiLine
    ? `${QUEUE_KEY} 提交 · ${BREAK_KEY} 换行`
    : `${SEND_KEY} 提交 · ${BREAK_KEY} 换行`;

  return (
    <div
      className={`q-editor${compact ? ' is-compact' : ''}${source ? ' is-source' : ''}${expanded ? ' is-expanded' : ''}${missing ? ' is-missing' : ''}${drag ? ' is-drag' : ''}${disabled ? ' is-disabled' : ''}`}
      data-testid={testId}
    >
      {attChips ? <div className="q-editor-atts">{attChips}</div> : null}
      <textarea
        ref={mergeRefs(localRef, inputRef)}
        className="q-editor-in"
        rows={compact ? 2 : 3}
        disabled={disabled}
        value={value}
        onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
        onPaste={handlePaste}
        onKeyDown={handleKeyDown}
        placeholder={placeholder}
        aria-label={ariaLabel}
        data-testid={`${testId}-textarea`}
      />
      <div className="q-editor-bar">
        <div className="q-ed-left">
          {canAttach && onPickFiles ? (
            <button
              type="button"
              className="q-up-btn short"
              disabled={disabled}
              onClick={onPickFiles}
              title="添加图片或文件（支持粘贴截图与拖入）"
              data-testid="card-upload-btn"
            >
              <Paperclip aria-hidden="true" />
              <span>图片 / 文件</span>
              {attCount > 0 ? (
                <span className="q-up-count" data-testid="card-upload-count">
                  {attCount}/{UPLOAD_MAX_FILES}
                </span>
              ) : null}
            </button>
          ) : null}
          {desktop && onSubmit ? <span className="q-ed-hint">{hint}</span> : null}
        </div>
        <div className="q-ed-right">
          <button
            type="button"
            className={`q-ed-tool${source ? ' is-on' : ''}`}
            disabled={disabled}
            aria-pressed={source}
            aria-label={source ? '退出源码模式' : '切换源码模式'}
            title={source ? '退出等宽源码模式' : '等宽源码模式（写代码或 Markdown）'}
            onClick={() => setSource((v: boolean) => !v)}
            data-testid={`${testId}-source`}
          >
            <Code2 aria-hidden="true" />
          </button>
          <button
            type="button"
            className={`q-ed-tool${expanded ? ' is-on' : ''}`}
            disabled={disabled}
            aria-pressed={expanded}
            aria-label={expanded ? '收起输入框' : '放大编辑'}
            title={expanded ? '收起输入框（Esc）' : '放大编辑'}
            onClick={() => setExpanded((v: boolean) => !v)}
            data-testid={`${testId}-expand`}
          >
            {expanded ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
          </button>
        </div>
      </div>
      {drag && canAttach ? <div className="cp-drop">松开就加进附件</div> : null}
    </div>
  );
};

/** 动作行右侧 ⋯ 更多菜单：收起低频高危动作“停止话题”，并做就地二次确认 */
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
              <div className="q-more-confirm-t">确认停止当前话题？</div>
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
                  className="btn sm qf-danger"
                  disabled={stopPending}
                  data-testid="question-confirm-stop"
                  onClick={() => {
                    setConfirming(false);
                    setOpen(false);
                    onStop();
                  }}
                >
                  停止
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
              <span>停止话题</span>
            </button>
          )}
        </div>
      ) : null}
    </div>
  );
};

/** 底部退让条：问题卡展开等待作答时替代底部大输入框，避免两个输入框抢焦点 */
export const QuestionYieldBar: React.FC<{
  count: number;
  onSwitchChat: () => void;
}> = ({ count, onSwitchChat }) => (
  <div className="q-yield-dock" data-testid="question-yield-bar" role="region" aria-label="问题卡作答提示">
    <div className="q-yield-bar">
      <span className="q-yield-l">
        <span className="q-yield-dot" aria-hidden="true" />
        <span className="q-yield-txt">
          {count > 1 ? `正在上方问题卡作答（共 ${count} 题）` : '正在上方问题卡作答'}
        </span>
      </span>
      <button
        type="button"
        className="q-yield-btn short"
        data-testid="dock-switch-chat"
        onClick={onSwitchChat}
      >
        先聊别的
      </button>
    </div>
  </div>
);

/** 点“先聊别的”后底栏上方的轻提示条，可一键切回上方问题卡 */
export const QuestionAsideBanner: React.FC<{
  queued: boolean;
  onBack: () => void;
}> = ({ queued, onBack }) => (
  <div className="q-aside-wrap" data-testid="question-aside-banner">
    <div className="q-aside-banner">
      <span className="q-aside-banner-t">
        {queued
          ? '上方问题卡暂留着，这里发出的消息会排在后面，不会顶掉题目'
          : '上方问题卡暂留着，这里发出的消息按独立对话发送'}
      </span>
      <button
        type="button"
        className="q-aside-back short"
        data-testid="dock-back-question"
        onClick={onBack}
      >
        回到问题卡
      </button>
    </div>
  </div>
);
