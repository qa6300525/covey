/** 统一浮层定位与挂载：通过 Portal 挂到 .cv，用 fixed 坐标并按 .main / 视口安全区自适应对齐与夹紧，防止被侧栏或屏幕边缘裁切。 */
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { anchorPop, type AnchorPopBox } from './popPlace';
import { watchPopDismiss } from './popDismiss';
import { usePaneFocused } from './PaneContext';

export interface FloatingPopOptions {
  open: boolean;
  triggerRef: RefObject<HTMLElement | null>;
  popRef: RefObject<HTMLElement | null>;
  width: number;
  estHeight?: number;
  align?: 'left' | 'right';
  prefer?: 'below' | 'above';
  gap?: number;
  edge?: number;
  /** 为 false 时不接管（例如手机端由 CSS 贴底抽屉接管） */
  enabled?: boolean;
  onClose?: () => void;
}

export function portalRoot(): Element {
  return document.querySelector('.cv') ?? document.body;
}

export function mainBoundsOf(trigger: HTMLElement | null, vw: number, edge: number): { left: number; right: number } {
  const main: HTMLElement | null = trigger?.closest<HTMLElement>('.st-main, .main') ?? null;
  if (!main) return { left: edge, right: vw - edge };
  const r: DOMRect = main.getBoundingClientRect();
  return {
    left: Math.max(edge, Math.ceil(r.left) + edge),
    right: Math.min(vw - edge, Math.floor(r.right) - edge),
  };
}

export function visibleViewport(): { width: number; height: number } {
  const vv: VisualViewport | null | undefined = typeof window !== 'undefined' ? window.visualViewport : undefined;
  const cv: Element | null = typeof document !== 'undefined' ? document.querySelector('.cv') : null;
  const rawAppH: string = cv ? getComputedStyle(cv).getPropertyValue('--app-h').trim() : '';
  const appH: number = rawAppH.endsWith('px') ? parseFloat(rawAppH) : NaN;
  const width: number = vv?.width && vv.width > 0 ? Math.min(window.innerWidth, vv.width) : window.innerWidth;
  const heights: number[] = [window.innerHeight];
  if (vv?.height && vv.height > 0) heights.push(vv.height);
  if (Number.isFinite(appH) && appH > 0) heights.push(appH);
  return { width, height: Math.min(...heights) };
}

export function useFloatingPop(opts: FloatingPopOptions): CSSProperties | undefined {
  const { open, triggerRef, popRef, width, estHeight = 280, align = 'right', prefer = 'below', gap = 6, edge = 8, enabled = true, onClose } = opts;
  const [box, setBox] = useState<AnchorPopBox | null>(null);

  useLayoutEffect(() => {
    if (!open || !enabled) {
      setBox(null);
      return undefined;
    }
    const fit = (): void => {
      const trig: HTMLElement | null = triggerRef.current;
      if (!trig) return;
      const tr: DOMRect = trig.getBoundingClientRect();
      const { width: vw, height: vh } = visibleViewport();
      const measuredH: number = popRef.current?.offsetHeight || estHeight;
      const next: AnchorPopBox = anchorPop({
        trigger: { left: tr.left, right: tr.right, top: tr.top, bottom: tr.bottom },
        width,
        height: measuredH,
        viewport: { width: vw, height: vh },
        bounds: mainBoundsOf(trig, vw, edge),
        align,
        prefer,
        gap,
        edge,
      });
      setBox((cur: AnchorPopBox | null) =>
        cur && cur.left === next.left && cur.width === next.width && cur.top === next.top && cur.bottom === next.bottom && cur.maxHeight === next.maxHeight
          ? cur
          : next,
      );
    };
    fit();
    const raf: number = window.requestAnimationFrame(fit);
    let roRaf = 0;
    const scheduleFit = (): void => {
      if (roRaf) return;
      roRaf = window.requestAnimationFrame(() => {
        roRaf = 0;
        fit();
      });
    };
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(scheduleFit);
    if (popRef.current) ro?.observe(popRef.current);
    if (triggerRef.current) ro?.observe(triggerRef.current);
    const vv: VisualViewport | null | undefined = window.visualViewport;
    vv?.addEventListener('resize', scheduleFit);
    window.addEventListener('cv-kb', scheduleFit);
    window.addEventListener('resize', scheduleFit);
    window.addEventListener('scroll', scheduleFit, true);
    return () => {
      window.cancelAnimationFrame(raf);
      if (roRaf) window.cancelAnimationFrame(roRaf);
      ro?.disconnect();
      vv?.removeEventListener('resize', scheduleFit);
      window.removeEventListener('cv-kb', scheduleFit);
      window.removeEventListener('resize', scheduleFit);
      window.removeEventListener('scroll', scheduleFit, true);
    };
  }, [open, enabled, triggerRef, popRef, width, estHeight, align, prefer, gap, edge]);

  const paneFocused: boolean = usePaneFocused();
  const paneActive: boolean = usePaneActive();
  const onCloseRef = useRef<(() => void) | undefined>(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);
  const hasOnClose: boolean = Boolean(onClose);

  useEffect(() => {
    if (!open || !enabled || !hasOnClose) return undefined;
    return watchPopDismiss({
      triggerRef,
      popRef,
      onClose: () => onCloseRef.current?.(),
      paneFocused,
    });
  }, [open, enabled, hasOnClose, triggerRef, popRef, paneFocused]);

  useEffect(() => {
    if (open && enabled && !paneActive) {
      onCloseRef.current?.();
    }
  }, [open, enabled, paneActive]);

  if (!open || !enabled || !box) return undefined;
  return {
    position: 'fixed',
    left: box.left,
    right: 'auto',
    width: box.width,
    ...(box.top !== undefined ? { top: box.top, bottom: 'auto' } : { top: 'auto', bottom: box.bottom }),
    maxHeight: box.maxHeight,
    zIndex: 'var(--z-modal)' as unknown as number,
  };
}
