import React, { forwardRef, useCallback, useEffect, useImperativeHandle, useRef } from 'react';
import { FIT, MAX_SCALE, MOVE_PX, clampView, fitScaleForRotation, isDoubleTap, normalizeRotation, pinch, swipeOf, toggleAt, transformOf, wheelScale, zoomAt, zoomed } from './zoom';
import type { Box, Pt, Tap, View } from './zoom';
import './images.css';
import './lightbox.css';

/** 看大图的舞台（TurnImages.tsx 的 Lightbox、输入框附件的 DraftLightbox 共用）：手势自己接，整页仍不缩放（pageMotion.ts 的 useNoZoom）。
 *  - 手机：双指捏合放大缩小，双击放大到点的位置、再双击回原样，放大后一指拖着看；没放大时左右滑换一张（有几张时）。
 *  - 电脑：双击放大或回原样，滚轮、触控板捏合以鼠标处为准缩放，放大后按住拖。
 *  - 点图外的空白处关（onBackdrop），拖过、捏过的那一下不算点。换一张（resetKey 变了）回原样。
 *  舞台和图都是 touch-action: none：浏览器不再自己滚、缩放，指针事件全交给这里（lightbox.css）。算法在 zoom.ts。 */
export interface ZoomHandle {
  /** 放大了就回原样，没放大就以舞台中心放到 zoom.ts 的 TAP_SCALE 倍（放大钮） */
  toggle: () => void;
  /** 以舞台中心乘 k 倍（键盘 + -） */
  zoomBy: (k: number) => void;
  reset: () => void;
}

type Gesture =
  | { kind: 'none' }
  | { kind: 'pinch'; start: View; a0: Pt; b0: Pt; ids: [number, number] }
  | { kind: 'pan' | 'swipe'; start: View; p0: Pt; id: number; moved: boolean; touch: boolean; onImg: boolean };

export const ZoomStage = forwardRef<ZoomHandle, {
  src: string;
  alt: string;
  resetKey: string;
  rotation?: number;
  onBackdrop: () => void;
  /** 没放大时左右滑：-1 上一张、1 下一张；没有就不换 */
  onSwipe?: (d: -1 | 1) => void;
  onZoomed?: (z: boolean) => void;
  onScaleChange?: (s: number) => void;
}>(({ src, alt, resetKey, rotation = 0, onBackdrop, onSwipe, onZoomed, onScaleChange }, ref) => {
  const stageRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const view = useRef<View>(FIT);
  const rotRef = useRef<number>(normalizeRotation(rotation));
  rotRef.current = normalizeRotation(rotation);
  const was = useRef<boolean>(false);
  const lastScale = useRef<number>(1);
  const pts = useRef<Map<number, Pt>>(new Map());
  const g = useRef<Gesture>({ kind: 'none' });
  const lastTap = useRef<Tap | null>(null);
  /** 拖过、捏过、双击过的那一下跟着来的 click 不算点（不关看大图）：只认这个时刻之前的；没有 click 跟来时也不会挡住后面真点的 */
  const noClickUntil = useRef<number>(0);
  const swallow = (): void => {
    noClickUntil.current = Date.now() + 400;
  };

  const boxes = useCallback((): [Box, Box] | null => {
    const st: HTMLDivElement | null = stageRef.current;
    const im: HTMLImageElement | null = imgRef.current;
    if (!st || !im) return null;
    const sw: number = st.clientWidth;
    const sh: number = st.clientHeight;
    const iw: number = im.offsetWidth;
    const ih: number = im.offsetHeight;
    if (sw <= 0 || sh <= 0 || iw <= 0 || ih <= 0) return null;
    return [{ w: sw, h: sh }, { w: iw, h: ih }];
  }, []);

  /** 画出这一刻：anim 为 true 时带过渡（双击、松手回弹、旋转），手指跟着动时不带 */
  const paint = useCallback((v: View, anim: boolean): void => {
    view.current = v;
    const im: HTMLImageElement | null = imgRef.current;
    const st: HTMLDivElement | null = stageRef.current;
    const deg: number = rotRef.current;
    if (im) {
      im.classList.toggle('lbx-anim', anim);
      const b = boxes();
      const base: number = b ? fitScaleForRotation(b[0], b[1], deg) : 1;
      const drawn: View = base !== 1 ? { ...v, s: v.s * base } : v;
      im.style.transform = deg === 0 && v.s === 1 && v.x === 0 && v.y === 0 ? '' : transformOf(drawn, deg);
    }
    const z: boolean = zoomed(v);
    if (st) st.classList.toggle('zoomed', z);
    if (z !== was.current) {
      was.current = z;
      onZoomed?.(z);
    }
    if (Math.abs(v.s - lastScale.current) > 0.005) {
      lastScale.current = v.s;
      onScaleChange?.(v.s);
    }
  }, [boxes, onScaleChange, onZoomed]);

  const fit = useCallback((v: View, anim: boolean): void => {
    const b = boxes();
    paint(b ? clampView(v, b[0], b[1], MAX_SCALE, rotRef.current) : FIT, anim);
  }, [boxes, paint]);

  useImperativeHandle(ref, () => ({
    toggle: () => {
      const b = boxes();
      if (b) {
        const next = zoomed(view.current)
          ? FIT
          : clampView(zoomAt(view.current, toggleAt(FIT, { x: 0, y: 0 }, b[0], b[1]).s, { x: 0, y: 0 }), b[0], b[1], MAX_SCALE, rotRef.current);
        paint(next, true);
      }
    },
    zoomBy: (k: number) => fit(zoomAt(view.current, view.current.s * k, { x: 0, y: 0 }), true),
    reset: () => paint(FIT, true),
  }), [boxes, fit, paint]);

  // 旋转角度变化时按新宽高边界平滑重绘
  const prevRotRef = useRef<number>(normalizeRotation(rotation));
  useEffect(() => {
    const deg = normalizeRotation(rotation);
    rotRef.current = deg;
    if (prevRotRef.current === deg) return;
    prevRotRef.current = deg;
    fit(view.current, true);
  }, [rotation, fit]);

  // 换一张、窗口大小变了：回原样并清掉可能残留的拖拽光标态
  useEffect(() => {
    pts.current.clear();
    g.current = { kind: 'none' };
    lastTap.current = null;
    stageRef.current?.classList.remove('dragging');
    paint(FIT, false);
  }, [resetKey, paint]);
  useEffect(() => {
    const again = (): void => paint(FIT, false);
    window.addEventListener('resize', again);
    return () => window.removeEventListener('resize', again);
  }, [paint]);
  useEffect(() => {
    const st: HTMLDivElement | null = stageRef.current;
    if (!st || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(() => {
      if (zoomed(view.current)) fit(view.current, false);
    });
    ro.observe(st);
    return () => ro.disconnect();
  }, [fit]);

  const onImgLoad = useCallback((): void => {
    if (zoomed(view.current)) fit(view.current, false);
    else paint(FIT, false);
  }, [fit, paint]);

  const rel = (e: { clientX: number; clientY: number }): Pt => {
    const r: DOMRect | undefined = stageRef.current?.getBoundingClientRect();
    return r ? { x: e.clientX - r.left - r.width / 2, y: e.clientY - r.top - r.height / 2 } : { x: 0, y: 0 };
  };
  const onImage = (e: { clientX: number; clientY: number }): boolean => {
    const r: DOMRect | undefined = imgRef.current?.getBoundingClientRect();
    return !!r && e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
  };

  // 滚轮要能 preventDefault，React 的 onWheel 是 passive，所以自己挂
  useEffect(() => {
    const st: HTMLDivElement | null = stageRef.current;
    if (!st) return undefined;
    const wheel = (e: WheelEvent): void => {
      e.preventDefault();
      const s: number = wheelScale(view.current.s, e.deltaY, e.ctrlKey);
      fit(zoomAt(view.current, s, rel(e)), false);
    };
    st.addEventListener('wheel', wheel, { passive: false });
    return () => st.removeEventListener('wheel', wheel);
  }, [fit]);

  const startOne = (id: number, p: Pt, touch: boolean, img: boolean): void => {
    g.current = { kind: zoomed(view.current) ? 'pan' : 'swipe', start: view.current, p0: p, id, moved: false, touch, onImg: img };
  };

  const down = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // 指针已经没了：照常
    }
    const p: Pt = rel(e);
    pts.current.set(e.pointerId, p);
    if (pts.current.size >= 2) {
      const [[ia, a0], [ib, b0]] = [...pts.current.entries()];
      const start: View = zoomed(view.current) ? view.current : FIT;
      g.current = { kind: 'pinch', start, a0, b0, ids: [ia, ib] };
      lastTap.current = null;
      swallow();
    } else {
      startOne(e.pointerId, p, e.pointerType !== 'mouse', onImage(e));
    }
    imgRef.current?.classList.remove('lbx-anim');
  };

  const move = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (!pts.current.has(e.pointerId)) return;
    const p: Pt = rel(e);
    pts.current.set(e.pointerId, p);
    const cur: Gesture = g.current;
    if (cur.kind === 'pinch') {
      const a1: Pt | undefined = pts.current.get(cur.ids[0]);
      const b1: Pt | undefined = pts.current.get(cur.ids[1]);
      if (a1 && b1) fit(pinch(cur.start, cur.a0, cur.b0, a1, b1), false);
      return;
    }
    if (cur.kind === 'none' || cur.id !== e.pointerId) return;
    const dx: number = p.x - cur.p0.x;
    const dy: number = p.y - cur.p0.y;
    if (!cur.moved && Math.hypot(dx, dy) < MOVE_PX) return;
    cur.moved = true;
    if (cur.kind === 'pan') {
      stageRef.current?.classList.add('dragging');
      fit({ s: cur.start.s, x: cur.start.x + dx, y: cur.start.y + dy }, false);
    } else if (cur.touch && onSwipe && Math.abs(dx) > Math.abs(dy)) {
      paint({ s: 1, x: dx, y: 0 }, false); // 跟着手指横移，松手再决定换不换
    }
  };

  const up = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (!pts.current.has(e.pointerId)) return;
    pts.current.delete(e.pointerId);
    stageRef.current?.classList.remove('dragging');
    const cur: Gesture = g.current;
    if (cur.kind === 'pinch') {
      const left: [number, Pt] | undefined = [...pts.current.entries()][0];
      if (left) {
        // 抬起一指：剩下那指接着拖（不算滑动换图，也不算点）
        g.current = { kind: 'pan', start: view.current, p0: left[1], id: left[0], moved: true, touch: true, onImg: false };
      } else {
        g.current = { kind: 'none' };
        swallow();
        fit(view.current, true); // 捏到 1 倍以下的回弹
      }
      return;
    }
    if (cur.kind === 'none' || cur.id !== e.pointerId) return;
    g.current = { kind: 'none' };
    if (cur.moved) {
      swallow();
      if (cur.kind === 'swipe') {
        const p: Pt = rel(e);
        const d: -1 | 0 | 1 = e.type === 'pointerup' && cur.touch ? swipeOf(p.x - cur.p0.x, p.y - cur.p0.y) : 0;
        paint(FIT, true);
        if (d && onSwipe) onSwipe(d);
      } else if (cur.kind === 'pan') {
        fit(view.current, true);
      }
      return;
    }
    if (e.type !== 'pointerup') return;
    // 一下点击：落在图上的两下是双击（放大或回原样）；点在空白处交给 click 关
    const tap: Tap = { t: Date.now(), ...rel(e) };
    if (cur.onImg && isDoubleTap(lastTap.current, tap)) {
      lastTap.current = null;
      swallow();
      const b = boxes();
      if (b) paint(toggleAt(view.current, tap, b[0], b[1]), true);
      return;
    }
    lastTap.current = cur.onImg ? tap : null;
  };

  const click = (e: React.MouseEvent<HTMLDivElement>): void => {
    e.stopPropagation();
    if (Date.now() < noClickUntil.current) {
      noClickUntil.current = 0;
      return;
    }
    if (!onImage(e) && !zoomed(view.current)) onBackdrop();
  };

  return (
    <div ref={stageRef} className="lbx-stage zoomable" onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onClick={click}>
      <img ref={imgRef} src={src} alt={alt} draggable={false} onLoad={onImgLoad} onDragStart={(e: React.DragEvent) => e.preventDefault()} />
    </div>
  );
});
ZoomStage.displayName = 'ZoomStage';

