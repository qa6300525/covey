import React, { useEffect, useRef } from 'react';
import { X } from 'lucide-react';

/** 手机：从底部弹出的面板。点外面、按 Esc、点右上角、把顶上那条往下拖都收起 */
export const Sheet: React.FC<{ title: string; onClose: () => void; children: React.ReactNode }> = ({ title, onClose, children }) => {
  const panel = useRef<HTMLDivElement>(null);
  const drag = useRef<{ y: number; on: boolean }>({ y: 0, on: false });
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);
  // 跟手位移直接写到 DOM，不走 state
  const onTouchStart = (e: React.TouchEvent): void => {
    if (e.touches.length !== 1) return;
    drag.current = { y: e.touches[0].clientY, on: true };
  };
  const onTouchMove = (e: React.TouchEvent): void => {
    const el: HTMLDivElement | null = panel.current;
    if (!drag.current.on || !el || e.touches.length !== 1) return;
    const dy: number = Math.max(0, e.touches[0].clientY - drag.current.y);
    el.style.transition = 'none';
    el.style.transform = `translate3d(0, ${dy}px, 0)`;
  };
  const onTouchEnd = (e: React.TouchEvent): void => {
    const el: HTMLDivElement | null = panel.current;
    const dy: number = drag.current.on && e.type === 'touchend' ? e.changedTouches[0].clientY - drag.current.y : 0;
    drag.current = { y: 0, on: false };
    if (el) {
      el.style.removeProperty('transition');
      el.style.removeProperty('transform');
    }
    if (dy > 72) onClose();
  };
  return (
    <div className="m-sheet-wrap" role="dialog" aria-modal="true" aria-label={title}>
      <div className="m-sheet-scrim" onClick={onClose} />
      <div className="m-sheet" ref={panel}>
        <div className="m-sheet-hd" onTouchStart={onTouchStart} onTouchMove={onTouchMove} onTouchEnd={onTouchEnd} onTouchCancel={onTouchEnd}>
          <b>{title}</b>
          <button type="button" className="m-sheet-x" onClick={onClose} aria-label="收起">
            <X />
          </button>
        </div>
        <div className="m-sheet-bd">{children}</div>
      </div>
    </div>
  );
};
