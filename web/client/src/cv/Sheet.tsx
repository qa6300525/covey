import React, { useEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { X } from 'lucide-react';
import {
  beginSheetBodyDrag,
  hasActiveSelection,
  moveSheetBodyDrag,
  sheetDragClose,
  sheetDragOffset,
  sheetScrimOpacity,
  type SheetBodyDragState,
} from './gesture';

/**
 * 手机底部弹出面板（W50 UI-B3）：
 * - Props 完全向后兼容（title / onClose / children 必填，其余均可选），供既有调用方与 B4′ 直接复用
 * - 顶栏与正文滚到顶均支持速度惯性甩手关闭（0.5px/ms）与 1.3 垂直/水平方向锁（横滑表格/选项不误关）
 * - 选字保护 + 阻尼跟手 + 遮罩透明度联动 + 路由切换自动关闭防残余遮罩
 */
export const Sheet: React.FC<{
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  className?: string;
  closeOnEscape?: boolean;
  closeOnRouteChange?: boolean;
}> = ({
  title,
  onClose,
  children,
  className,
  closeOnEscape = true,
  closeOnRouteChange = true,
}) => {
  const panel = useRef<HTMLDivElement>(null);
  const scrim = useRef<HTMLDivElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const drag = useRef<SheetBodyDragState | null>(null);
  const loc = useLocation();
  const openedPath = useRef<string>(loc.pathname);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  // 路由切换时自动关闭抽屉，防止切页后残留半透明遮罩
  useEffect(() => {
    if (!closeOnRouteChange) return;
    if (loc.pathname !== openedPath.current) {
      closeRef.current();
    }
  }, [loc.pathname, closeOnRouteChange]);

  useEffect(() => {
    if (!closeOnEscape) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') closeRef.current();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [closeOnEscape]);

  const applyOffset = (offset: number): void => {
    const el: HTMLDivElement | null = panel.current;
    const bg: HTMLDivElement | null = scrim.current;
    if (el) {
      el.classList.add('dragging');
      el.style.transform = `translate3d(0, ${offset}px, 0)`;
    }
    if (bg) {
      bg.classList.add('dragging');
      bg.style.opacity = String(sheetScrimOpacity(offset, el?.offsetHeight || 480));
    }
  };

  const resetVisual = (): void => {
    const el: HTMLDivElement | null = panel.current;
    const bg: HTMLDivElement | null = scrim.current;
    if (el) {
      el.classList.remove('dragging');
      el.style.removeProperty('transform');
    }
    if (bg) {
      bg.classList.remove('dragging');
      bg.style.removeProperty('opacity');
    }
  };

  const startDrag = (e: React.TouchEvent, fromBody: boolean): void => {
    if (e.touches.length !== 1) return;
    const touch: React.Touch = e.touches[0];
    const atTop: boolean = !fromBody || (body.current?.scrollTop ?? 0) <= 0;
    const selecting: boolean = fromBody && hasActiveSelection(typeof window !== 'undefined' ? window.getSelection() : null);
    drag.current = beginSheetBodyDrag({
      x: touch.clientX,
      y: touch.clientY,
      at: performance.now(),
      atTop,
      selecting,
    });
  };

  const moveDrag = (e: React.TouchEvent, fromBody: boolean): void => {
    const st: SheetBodyDragState | null = drag.current;
    if (!st || e.touches.length !== 1) return;
    const touch: React.Touch = e.touches[0];
    const atTop: boolean = !fromBody || (body.current?.scrollTop ?? 0) <= 0;
    const selecting: boolean = fromBody && hasActiveSelection(typeof window !== 'undefined' ? window.getSelection() : null);
    const res = moveSheetBodyDrag(st, {
      x: touch.clientX,
      y: touch.clientY,
      at: performance.now(),
      atTop,
      selecting,
    });
    drag.current = res.state;
    if (res.state.mode === 'drag') {
      applyOffset(res.offset);
    } else if (res.state.mode === 'scroll') {
      resetVisual();
    }
  };

  const endDrag = (e: React.TouchEvent): void => {
    const st: SheetBodyDragState | null = drag.current;
    drag.current = null;
    resetVisual();
    if (!st || st.mode !== 'drag' || e.type !== 'touchend') return;
    const touch: React.Touch | undefined = e.changedTouches[0];
    if (!touch) return;
    const rawDy: number = touch.clientY - st.lockY;
    const dt: number = Math.max(1, performance.now() - st.lockAt);
    if (sheetDragClose(sheetDragOffset(rawDy), dt) || sheetDragClose(rawDy, dt)) {
      onClose();
    }
  };

  return (
    <div className="m-sheet-wrap" role="dialog" aria-modal="true" aria-label={title}>
      <div className="m-sheet-scrim" ref={scrim} onClick={onClose} />
      <div className={`m-sheet${className ? ` ${className}` : ''}`} ref={panel}>
        <div
          className="m-sheet-hd"
          onTouchStart={(e) => startDrag(e, false)}
          onTouchMove={(e) => moveDrag(e, false)}
          onTouchEnd={endDrag}
          onTouchCancel={endDrag}
        >
          <b>{title}</b>
          <button type="button" className="m-sheet-x" onClick={onClose} aria-label="收起">
            <X />
          </button>
        </div>
        <div
          className="m-sheet-bd"
          ref={body}
          onTouchStart={(e) => startDrag(e, true)}
          onTouchMove={(e) => moveDrag(e, true)}
          onTouchEnd={endDrag}
          onTouchCancel={endDrag}
        >
          {children}
        </div>
      </div>
    </div>
  );
};
