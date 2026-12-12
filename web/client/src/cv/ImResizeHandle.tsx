/**
 * 聊天区内部栏宽拖拽句柄（左栏 240–420px / 右侧抽屉 320–520px）：
 * - 支持鼠标/触控笔拖拽、双击复位默认宽度、键盘左右方向键微调与 Home 复位；
 * - 独立于主站 PaneHandle，不写入全局 html 变量，仅控制聊天区局部 CSS 变量。
 */
import React, { useCallback, useRef } from 'react';

export const IM_LIST_WIDTH_DEFAULT = 312;
export const IM_LIST_WIDTH_MIN = 240;
export const IM_LIST_WIDTH_MAX = 420;
export const IM_DRAWER_WIDTH_DEFAULT = 360;
export const IM_DRAWER_WIDTH_MIN = 320;
export const IM_DRAWER_WIDTH_MAX = 520;

export const IM_LIST_WIDTH_STORAGE_KEY = 'covey.im.listWidth.v1';
export const IM_DRAWER_WIDTH_STORAGE_KEY = 'covey.im.drawerWidth.v1';

export function clampImPaneWidth(raw: number, min: number, max: number): number {
  if (!Number.isFinite(raw)) return min;
  return Math.round(Math.max(min, Math.min(max, raw)));
}

export function loadImPaneWidth(storageKey: string, fallback: number, min: number, max: number): number {
  if (typeof localStorage === 'undefined') return fallback;
  try {
    const raw = Number(localStorage.getItem(storageKey));
    if (!Number.isFinite(raw) || raw <= 0) return fallback;
    return clampImPaneWidth(raw, min, max);
  } catch {
    return fallback;
  }
}

export function saveImPaneWidth(storageKey: string, width: number): boolean {
  if (typeof localStorage === 'undefined') return false;
  try {
    localStorage.setItem(storageKey, String(Math.round(width)));
    return true;
  } catch {
    return false;
  }
}

export interface ImResizeHandleProps {
  /** 'right' 表示拖动手柄向右移动增大宽度（左栏）；'left' 表示向左移动增大宽度（右抽屉） */
  edge: 'right' | 'left';
  value: number;
  defaultValue: number;
  min: number;
  max: number;
  label: string;
  testId?: string;
  onChange: (next: number) => void;
  onCommit: (next: number) => void;
  onDraggingChange?: (dragging: boolean) => void;
}

export const ImResizeHandle: React.FC<ImResizeHandleProps> = React.memo(
  ({ edge, value, defaultValue, min, max, label, testId, onChange, onCommit, onDraggingChange }) => {
    const dragRef = useRef<{ startX: number; startW: number; lastW: number; pointerId: number } | null>(null);

    const onPointerDown = useCallback(
      (e: React.PointerEvent<HTMLDivElement>) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        dragRef.current = { startX: e.clientX, startW: value, lastW: value, pointerId: e.pointerId };
        onDraggingChange?.(true);
      },
      [onDraggingChange, value],
    );

    const onPointerMove = useCallback(
      (e: React.PointerEvent<HTMLDivElement>) => {
        const d = dragRef.current;
        if (!d || d.pointerId !== e.pointerId) return;
        const delta = edge === 'right' ? e.clientX - d.startX : d.startX - e.clientX;
        const next = clampImPaneWidth(d.startW + delta, min, max);
        if (next !== d.lastW) {
          d.lastW = next;
          onChange(next);
        }
      },
      [edge, max, min, onChange],
    );

    const finishDrag = useCallback(
      (e: React.PointerEvent<HTMLDivElement>) => {
        const d = dragRef.current;
        if (!d || d.pointerId !== e.pointerId) return;
        dragRef.current = null;
        try {
          if (e.currentTarget.hasPointerCapture(e.pointerId)) {
            e.currentTarget.releasePointerCapture(e.pointerId);
          }
        } catch {
          // 忽略已释放的指针捕获
        }
        onDraggingChange?.(false);
        onCommit(d.lastW);
      },
      [onCommit, onDraggingChange],
    );

    const onDoubleClick = useCallback(() => {
      const next = clampImPaneWidth(defaultValue, min, max);
      onChange(next);
      onCommit(next);
    }, [defaultValue, max, min, onChange, onCommit]);

    const onKeyDown = useCallback(
      (e: React.KeyboardEvent<HTMLDivElement>) => {
        const step = e.shiftKey ? 32 : 16;
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault();
          const sign = e.key === 'ArrowRight' ? 1 : -1;
          const delta = edge === 'right' ? sign * step : -sign * step;
          const next = clampImPaneWidth(value + delta, min, max);
          onChange(next);
          onCommit(next);
        } else if (e.key === 'Home') {
          e.preventDefault();
          const next = clampImPaneWidth(defaultValue, min, max);
          onChange(next);
          onCommit(next);
        }
      },
      [defaultValue, edge, max, min, onChange, onCommit, value],
    );

    return (
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={label}
        aria-valuemin={min}
        aria-valuemax={max}
        aria-valuenow={Math.round(value)}
        tabIndex={0}
        className="im-resize-handle"
        data-testid={testId}
        title="拖拽调整宽度，双击恢复默认"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={finishDrag}
        onPointerCancel={finishDrag}
        onDoubleClick={onDoubleClick}
        onKeyDown={onKeyDown}
      />
    );
  },
);
