import React, { useEffect, useRef, useState } from 'react';
import { ArrowUp, AtSign, Code2, Maximize2, MessagesSquare, Paperclip, Plus, Square } from 'lucide-react';
import { toast } from 'sonner';
import { applyTextPaste, htmlLinksToMarkdown, NEWLINE_KEY, SEND_KEY, shouldUpgradeLiteOnInput } from './composerText';
import type { LaunchBox } from './launch';
import { LaunchLine, LaunchNote, LaunchPanel } from './LaunchPanel';
import { STOPPING_WORD } from './opWords';
import type { ComposerRoute } from './Composer';

/** 桌面与手机共用的发送 / 停止按钮：手机端严格保持现网 46px 圆形发送键（T205） */
export const ComposerSendButton: React.FC<{
  mobile: boolean;
  showStop?: boolean;
  stopping?: boolean;
  onStop?: () => void;
  stopTitle?: string;
  sendable: boolean;
  sendLabel: string;
  sendTitle: string;
  onSubmit: () => void;
}> = ({
  mobile,
  showStop = false,
  stopping = false,
  onStop,
  stopTitle,
  sendable,
  sendLabel,
  sendTitle,
  onSubmit,
}) => {
  if (mobile && showStop) {
    return (
      <button
        type="button"
        className={`send mstop${stopping ? ' stopping' : ''}`}
        onClick={stopping ? undefined : onStop}
        disabled={stopping}
        aria-busy={stopping}
        aria-label={stopping ? '正在停' : stopTitle || '停止'}
        title={stopping ? STOPPING_WORD : `${stopTitle || '停止这一轮'}（打字后这里变回发送）`}
        style={{ border: 0 }}
      >
        <Square />
      </button>
    );
  }
  return (
    <button
      type="button"
      className="send"
      onClick={onSubmit}
      disabled={!sendable}
      aria-label={sendLabel}
      title={sendTitle}
      style={{ border: 0 }}
    >
      <ArrowUp />
      {mobile ? null : <span className="send-lbl">{sendLabel}</span>}
    </button>
  );
};

export interface LiteUpgradeEvent {
  reason: 'focus' | 'change' | 'paste_rich' | 'drop' | 'action';
  focus?: boolean;
  text?: string;
  caret?: { start: number; end: number };
  openSource?: boolean;
  openBig?: boolean;
  afterAction?: 'at' | 'council';
}

export interface LiteComposerProps {
  desktop: boolean;
  placeholder: string;
  hint?: React.ReactNode;
  escHint?: string;
  extra?: React.ReactNode;
  config?: React.ReactNode;
  box: LaunchBox | null;
  fresh: boolean;
  launchOnly: boolean;
  route?: ComposerRoute | null;
  queuedSlot?: React.ReactNode;
  modeToggle?: React.ReactNode;
  noFiles: string;
  sendable: boolean;
  sendLabel: string;
  onStop?: () => void;
  stopping: boolean;
  stopTitle?: string;
  onSubmit: () => void;
  onFiles: (list: FileList | File[] | null | undefined) => void;
  onUpArrowRecall?: () => boolean;
  onUpgrade: (ev: LiteUpgradeEvent) => void;
}

/**
 * 首屏轻量输入壳（UI-B2′）：
 * - 首屏未聚焦且无草稿/附件时渲染原生 `<textarea>`，跳过 TipTap 同步初始化；
 * - 手机端保持现网单行 + 46px 圆形发送键布局（与完整 Composer 共用 ComposerSendButton）；
 * - 一旦 focus、键入文字（含 `/`、`@`）或粘贴富文本即同帧无缝升格完整 Composer，不丢字不丢光标。
 */
export const LiteComposer: React.FC<LiteComposerProps> = ({
  desktop,
  placeholder,
  hint,
  escHint,
  extra,
  config,
  box,
  fresh,
  launchOnly,
  route,
  queuedSlot,
  modeToggle,
  noFiles,
  sendable,
  sendLabel,
  onStop,
  stopping,
  stopTitle,
  onSubmit,
  onFiles,
  onUpArrowRecall,
  onUpgrade,
}) => {
  const [plusOpen, setPlusOpen] = useState<boolean>(false);
  const [drag, setDrag] = useState<boolean>(false);
  const plusRef = useRef<HTMLDivElement | null>(null);
  const pick = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!plusOpen) return undefined;
    const onDown = (e: PointerEvent): void => {
      if (plusRef.current && !plusRef.current.contains(e.target as Node)) setPlusOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setPlusOpen(false);
    };
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [plusOpen]);

  const triggerUpgrade = (ev: LiteUpgradeEvent): void => {
    if (!shouldUpgradeLiteOnInput({ reason: ev.reason, text: ev.text })) return;
    onUpgrade(ev);
  };

  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const files: File[] = Array.from(e.clipboardData?.files ?? []);
    if (files.length) {
      e.preventDefault();
      onFiles(files);
      triggerUpgrade({ reason: 'paste_rich', focus: true });
      return;
    }
    const html: string = e.clipboardData?.getData('text/html') ?? '';
    const plain: string = e.clipboardData?.getData('text/plain') ?? '';
    const md: string | null = htmlLinksToMarkdown(html, plain);
    if (md !== null) {
      e.preventDefault();
      const el: HTMLTextAreaElement = e.currentTarget;
      const edit = applyTextPaste(el.value, el.selectionStart ?? el.value.length, el.selectionEnd ?? el.value.length, md);
      triggerUpgrade({
        reason: 'paste_rich',
        focus: true,
        text: edit.value,
        caret: { start: edit.start, end: edit.end },
      });
      return;
    }
    if (html) {
      triggerUpgrade({ reason: 'paste_rich', focus: true });
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
    if (e.key === 'ArrowUp' && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.currentTarget.value.trim()) {
      if (onUpArrowRecall?.()) {
        e.preventDefault();
      }
    }
  };

  const dropProps = {
    onDragOver: (e: React.DragEvent): void => {
      if (!Array.from(e.dataTransfer?.types ?? []).includes('Files')) return;
      e.preventDefault();
      setDrag(true);
    },
    onDragLeave: (e: React.DragEvent): void => {
      if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
      setDrag(false);
    },
    onDrop: (e: React.DragEvent): void => {
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault();
      setDrag(false);
      onFiles(e.dataTransfer.files);
      triggerUpgrade({ reason: 'drop', focus: true });
    },
  };

  const fileInput = (
    <input
      ref={pick}
      type="file"
      multiple
      hidden
      onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
        onFiles(e.target.files);
        e.target.value = '';
        triggerUpgrade({ reason: 'action', focus: false });
      }}
    />
  );

  const liteArea = (
    <textarea
      className="cp-lite"
      data-testid="lite-composer-input"
      rows={1}
      value=""
      placeholder={placeholder}
      aria-label={placeholder}
      onFocus={(e: React.FocusEvent<HTMLTextAreaElement>) => {
        const el: HTMLTextAreaElement = e.currentTarget;
        triggerUpgrade({
          reason: 'focus',
          focus: true,
          text: el.value,
          caret: { start: el.selectionStart ?? el.value.length, end: el.selectionEnd ?? el.value.length },
        });
      }}
      onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => {
        const v: string = e.target.value;
        const pos: number = e.target.selectionStart ?? v.length;
        triggerUpgrade({
          reason: 'change',
          focus: true,
          text: v,
          caret: { start: pos, end: pos },
        });
      }}
      onKeyDown={handleKeyDown}
      onPaste={handlePaste}
    />
  );

  const sendTitle: string = route?.blocked || `${route?.title ? `${route.title}：` : ''}${sendLabel}（${SEND_KEY}）`;

  if (!desktop) {
    const canExtra: boolean = !fresh && !!(route?.onAtClick || route?.onCouncilClick);
    const showStop: boolean = (!!onStop || stopping) && !sendable;
    return (
      <>
        {box && !launchOnly ? <LaunchLine box={box} /> : null}
        {box && fresh && !launchOnly && box.open ? <LaunchPanel box={box} /> : null}
        {box && fresh && !launchOnly ? <LaunchNote box={box} /> : null}
        {config ? <div className="mcfg">{config}</div> : null}
        {queuedSlot}
        {escHint ? <div className="cp-esc-banner" role="status">{escHint}</div> : null}
        {modeToggle ? <div className="mcqmode">{modeToggle}</div> : null}
        {route?.top ? <div className="mcroute">{route.top}</div> : null}
        {route?.chip && !fresh ? <div className="mcchip">{route.chip}</div> : null}
        <div className={`mcomp${drag ? ' drag' : ''}`} data-composer-lite="1" {...dropProps}>
          {fileInput}
          <div className="pl-wrap" ref={plusRef}>
            <button
              type="button"
              className={`pl${plusOpen ? ' on' : ''}`}
              onClick={() => (canExtra ? setPlusOpen(!plusOpen) : pick.current?.click())}
              disabled={!canExtra && !!noFiles}
              aria-label={canExtra ? '添加附件、邀请子 Agent 或开启讨论室' : '添加图片或文件'}
              aria-expanded={canExtra ? plusOpen : undefined}
              title={canExtra ? '添加图片文件、邀请子 Agent 或开启讨论聊天室' : noFiles || '添加图片或文件'}
              style={{ border: 0 }}
            >
              <Plus />
            </button>
            {canExtra && plusOpen ? (
              <div className="pl-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  disabled={!!noFiles}
                  onClick={() => {
                    setPlusOpen(false);
                    if (noFiles) {
                      toast.message(noFiles);
                      return;
                    }
                    pick.current?.click();
                  }}
                >
                  <Paperclip /> 图片或文件
                </button>
                {route?.onAtClick ? (
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="at-model-btn"
                    onClick={() => {
                      setPlusOpen(false);
                      triggerUpgrade({ reason: 'action', focus: true, afterAction: 'at' });
                    }}
                  >
                    <AtSign /> 邀请模型当子 Agent
                  </button>
                ) : null}
                {route?.onCouncilClick ? (
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="council-open-btn"
                    onClick={() => {
                      setPlusOpen(false);
                      route.onCouncilClick?.();
                    }}
                  >
                    <MessagesSquare /> {route.councilActive ? '查看正在聊的讨论室' : '讨论聊天室'}
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
          <div className="in" style={{ padding: '6px 14px', display: 'flex', alignItems: 'center' }}>
            {liteArea}
          </div>
          <ComposerSendButton
            mobile
            showStop={showStop}
            stopping={stopping}
            onStop={onStop}
            stopTitle={stopTitle}
            sendable={sendable}
            sendLabel={sendLabel}
            sendTitle={route?.blocked || route?.title || sendLabel}
            onSubmit={onSubmit}
          />
        </div>
      </>
    );
  }

  return (
    <>
      {box && fresh && !launchOnly && box.open ? <LaunchPanel box={box} /> : null}
      {queuedSlot}
      <div className={`composer${drag ? ' drag' : ''}`} data-composer-lite="1" {...dropProps}>
        {fileInput}
        {box && !launchOnly ? <LaunchLine box={box} /> : null}
        {box && fresh && !launchOnly ? <LaunchNote box={box} /> : null}
        {route && !fresh ? route.top : null}
        {liteArea}
        <div className="bar">
          <button
            type="button"
            className="cp-ic"
            onClick={() => pick.current?.click()}
            disabled={!!noFiles}
            aria-label="添加图片或文件"
            title={noFiles || '添加图片或文件（也可以粘贴、拖进来）'}
          >
            <Plus />
          </button>
          {!fresh && route?.onAtClick ? (
            <button
              type="button"
              className="cp-ic"
              onClick={() => triggerUpgrade({ reason: 'action', focus: true, afterAction: 'at' })}
              aria-label="邀请模型作为子 Agent"
              title="邀请其他模型作为完整子 Agent 来工作（也可直接输入 @）"
              data-testid="at-model-btn"
            >
              <AtSign />
            </button>
          ) : null}
          {!fresh && route?.onCouncilClick ? (
            <button
              type="button"
              className={`mc-invite${route.councilActive ? ' open' : ''}`}
              onClick={route.onCouncilClick}
              aria-label={route.councilActive ? '查看正在聊的讨论聊天室' : '开启多模型讨论聊天室'}
              title={route.councilActive ? '当前话题有正在聊的讨论聊天室，点击定位查看' : '独立开启多模型讨论聊天室（选主持人与 2–4 位嘉宾围绕议题交锋）'}
              data-testid="council-open-btn"
            >
              <MessagesSquare />
              {route.councilActive ? '讨论室在聊' : '讨论室'}
            </button>
          ) : null}
          {route?.chip && !fresh ? <span className="cp-chip">{route.chip}</span> : null}
          {config ?? <span className="t3" style={{ fontSize: 12 }}>{extra}</span>}
          {config && extra ? <span className="t3 cp-extra" style={{ fontSize: 12 }}>{extra}</span> : null}
          <span className="sp" />
          {escHint ? (
            <span className="cp-kbhint cp-esc-warn" role="status">{escHint}</span>
          ) : (
            <span className="cp-kbhint" title={`${SEND_KEY} 发送 · ${NEWLINE_KEY} 换行`}>{hint ?? `${SEND_KEY} 发送`}</span>
          )}
          {modeToggle}
          <button
            type="button"
            className="cp-ic"
            onClick={() => triggerUpgrade({ reason: 'action', focus: true, openSource: true })}
            aria-pressed={false}
            aria-label="Markdown 源码"
            title="看 Markdown 源码"
          >
            <Code2 />
          </button>
          <button
            type="button"
            className="cp-ic"
            onClick={() => triggerUpgrade({ reason: 'action', focus: true, openBig: true })}
            aria-pressed={false}
            aria-label="放大"
            title="放大编辑"
          >
            <Maximize2 />
          </button>
          {onStop || stopping ? (
            <button
              type="button"
              className={`stopb${stopping ? ' stopping' : ''}`}
              onClick={stopping ? undefined : onStop}
              disabled={stopping}
              aria-busy={stopping}
              aria-label={stopping ? '正在停' : undefined}
              title={stopTitle}
            >
              <Square /> {stopping ? STOPPING_WORD : '停止'}
            </button>
          ) : null}
          <ComposerSendButton
            mobile={false}
            sendable={sendable}
            sendLabel={sendLabel}
            sendTitle={sendTitle}
            onSubmit={onSubmit}
          />
        </div>
        {drag ? <div className="cp-drop">松开就加进附件</div> : null}
      </div>
    </>
  );
};
