/**
 * 通用划词轻工具条（话题页、大厅/负责人对话、分屏画布与精读笔记共用）：
 * - 默认提供「追问这段」「记入笔记」「复制」，也支持通过 actions 参数传入精读等场景的定制动作；
 * - 挂入真实 DOM 后按实测宽高重新夹紧坐标，保证桌面窄分屏与手机 390px 均不裁切且按钮热区一致。
 */
import React, { useLayoutEffect, useRef, useState } from 'react';
import { BookmarkPlus, Copy, MessageSquarePlus } from 'lucide-react';
import { cleanNodeText, extractSelectionText, extractTurnContextFromElement } from './noteExcerptCtx';
import { clampSelectionCoords, isSelectionRectVisible } from './noteModel';
import './conversation-c.css';

export { clampSelectionCoords, extractSelectionText, isSelectionRectVisible };

export interface SelectionRectSnapshot {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface SelectionPopoverState {
  x: number;
  y: number;
  text: string;
  rect?: SelectionRectSnapshot;
  boundsLeft?: number;
  boundsRight?: number;
  boundsTop?: number;
  boundsBottom?: number;
  seq?: number;
  origSeq?: number;
  topicKey?: string;
  roomKey?: string;
  heading?: string;
}

export interface SelectionToolbarAction {
  id: string;
  label: string;
  icon: React.ReactNode;
  onClick: () => void;
  primary?: boolean;
  testId?: string;
}

function toRectSnapshot(r: DOMRect | DOMRectReadOnly): SelectionRectSnapshot {
  return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
}

/** 从当前浏览器 Selection 解析单条消息内的有效选区；跨消息、滚出可视区或在笔记/输入框内返回 null */
export function resolveFeedSelection(
  sel: Selection | null,
  feedRoot: Element | null,
  viewport: { width: number; height: number },
): SelectionPopoverState | null {
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
  const text: string = extractSelectionText(sel);
  if (!text) return null;

  const anchorNode: Node | null = sel.anchorNode;
  const focusNode: Node | null = sel.focusNode;
  if (!anchorNode || !focusNode) return null;

  const toEl = (n: Node): Element | null => (n.nodeType === 1 ? (n as Element) : n.parentElement);
  const anchorEl: Element | null = toEl(anchorNode);
  const focusEl: Element | null = toEl(focusNode);
  if (!anchorEl || !focusEl) return null;
  if (feedRoot && (!feedRoot.contains(anchorEl) || !feedRoot.contains(focusEl))) return null;
  if (anchorEl.closest('[data-note-ui="1"], input, textarea, [contenteditable="true"]')) return null;

  const host: Element | null = anchorEl.closest('[data-room-key], [data-seq], [data-canvas-host]');
  if (!host || !host.contains(focusEl)) return null;

  const rect: DOMRect = sel.getRangeAt(0).getBoundingClientRect();
  if (rect.width <= 0 && rect.height <= 0) return null;

  const feedRect: DOMRect | null = feedRoot ? feedRoot.getBoundingClientRect() : null;
  if (feedRect && !isSelectionRectVisible(rect, feedRect, viewport)) return null;

  const coords = clampSelectionCoords(rect, { ...viewport, top: feedRoot?.getBoundingClientRect().top ?? 0 });
  const ctx = extractTurnContextFromElement(anchorEl);
  const roomKey: string | undefined = host.getAttribute('data-room-key') || undefined;
  const blockEl: Element | null = anchorEl.closest('p, h1, h2, h3, h4, li, blockquote, td, th');
  const heading: string | undefined = ctx.heading || (blockEl && /^H[1-6]$/u.test(blockEl.tagName) ? cleanNodeText(blockEl) : undefined);

  return {
    x: coords.x,
    y: coords.y,
    text,
    rect: toRectSnapshot(rect),
    ...(feedRect
      ? {
          boundsLeft: feedRect.left,
          boundsRight: feedRect.right,
          boundsTop: feedRect.top,
          boundsBottom: feedRect.bottom,
        }
      : {}),
    ...(ctx.seq ? { seq: ctx.seq } : {}),
    ...(ctx.origSeq ? { origSeq: ctx.origSeq } : {}),
    ...(ctx.topicKey ? { topicKey: ctx.topicKey } : {}),
    ...(roomKey ? { roomKey } : {}),
    ...(heading ? { heading } : {}),
  };
}

/** 从当前浏览器 Selection 解析精读滚动区内的有效选区；选区滚出容器可视范围时返回 null */
export function resolveReadSelection(
  sel: Selection | null,
  readRoot: Element | null,
  viewport: { width: number; height: number; top?: number },
  barWidth = 280,
): SelectionPopoverState | null {
  if (!sel || sel.isCollapsed || !sel.rangeCount || !readRoot) return null;
  const range: Range = sel.getRangeAt(0);
  if (!readRoot.contains(range.commonAncestorContainer)) return null;
  const text: string = sel.toString().trim();
  if (!text) return null;

  const rect: DOMRect = range.getBoundingClientRect();
  if (rect.width <= 0 && rect.height <= 0) return null;

  const rootRect: DOMRect = readRoot.getBoundingClientRect();
  if (!isSelectionRectVisible(rect, rootRect, viewport)) return null;

  const topBound: number = viewport.top ?? rootRect.top;
  const coords = clampSelectionCoords(
    rect,
    {
      width: viewport.width,
      height: viewport.height,
      left: rootRect.left,
      right: rootRect.right,
      top: topBound,
      bottom: rootRect.bottom,
    },
    barWidth,
  );
  return {
    x: coords.x,
    y: coords.y,
    text,
    rect: toRectSnapshot(rect),
    boundsLeft: rootRect.left,
    boundsRight: rootRect.right,
    boundsTop: topBound,
    boundsBottom: rootRect.bottom,
  };
}

export interface SelectionToolbarProps {
  selection: SelectionPopoverState;
  onAsk?: () => void;
  onNote?: () => void;
  onCopy?: () => void;
  /** 自定义动作列表（例如精读视图）；传入后按相同按钮样式渲染，不再手写独立工具条 */
  actions?: readonly SelectionToolbarAction[];
  className?: string;
  ariaLabel?: string;
  testId?: string;
}

export const SelectionToolbar: React.FC<SelectionToolbarProps> = ({
  selection,
  onAsk,
  onNote,
  onCopy,
  actions,
  className,
  ariaLabel = '划词操作',
  testId = 'selection-toolbar',
}) => {
  const barRef = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<{ x: number; y: number }>({ x: selection.x, y: selection.y });

  const resolvedActions: readonly SelectionToolbarAction[] = actions ?? [
    ...(onAsk
      ? [{
          id: 'ask',
          label: '追问这段',
          icon: <MessageSquarePlus strokeWidth={1.6} aria-hidden="true" />,
          onClick: onAsk,
          testId: 'sel-ask-btn',
        }]
      : []),
    ...(onNote
      ? [{
          id: 'note',
          label: '记入笔记',
          icon: <BookmarkPlus strokeWidth={1.6} aria-hidden="true" />,
          onClick: onNote,
          testId: 'sel-note-btn',
        }]
      : []),
    ...(onCopy
      ? [{
          id: 'copy',
          label: '复制',
          icon: <Copy strokeWidth={1.6} aria-hidden="true" />,
          onClick: onCopy,
          testId: 'sel-copy-btn',
        }]
      : []),
  ];

  // 先按真实测量后的工具条宽高重算锚点，确保窄分屏与手机 390px 下不贴边裁切也不压选区
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = barRef.current;
    if (!el || !selection.rect || typeof window === 'undefined') {
      setPos({ x: selection.x, y: selection.y });
      return;
    }
    const measuredW: number = el.offsetWidth || 228;
    const measuredH: number = el.offsetHeight || 40;
    const next = clampSelectionCoords(
      selection.rect,
      {
        width: window.innerWidth,
        height: window.innerHeight,
        left: selection.boundsLeft,
        right: selection.boundsRight,
        top: selection.boundsTop,
        bottom: selection.boundsBottom,
      },
      measuredW,
      measuredH,
    );
    setPos((prev) => (prev.x === next.x && prev.y === next.y ? prev : next));
  }, [selection, resolvedActions.length]);

  if (!resolvedActions.length) return null;

  return (
    <div
      ref={barRef}
      className={className ? `sel-bar ${className}` : 'sel-bar'}
      role="toolbar"
      aria-label={ariaLabel}
      data-testid={testId}
      data-note-ui="1"
      style={{ left: pos.x, top: pos.y }}
      onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
    >
      {resolvedActions.map((act: SelectionToolbarAction) => (
        <button
          key={act.id}
          type="button"
          className={act.primary ? 'sel-bar-btn is-pri' : 'sel-bar-btn'}
          data-testid={act.testId}
          onClick={act.onClick}
        >
          {act.icon}
          <span>{act.label}</span>
        </button>
      ))}
    </div>
  );
};
