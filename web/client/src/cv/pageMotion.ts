/**
 * 手机端原生手感与页面过场（W50 UI-B3）：
 * 1. 同帧软键盘响应（useKeyboardFit）：focusin 当帧同步挂 .kb-open 与 html[data-kb="1"]（--sa-b: 0px），
 *    带 600ms 预收起窗（兼容外接实体键盘）、focusout 180/360ms 双检与 window.scrollTo(0, 0) 归零、
 *    iOS visualViewport 与 Android adjustResize/返回键收键盘兼容。
 * 2. 防误缩放（useNoZoom）：拦截 iOS gesturestart/gesturechange 与桌面触控板 ctrl+wheel，
 *    保留键盘 Ctrl/Cmd +/- 浏览器缩放。
 * 3. 100ms 滑动过场（usePageMotion）：仅手机端在进入/退出二级页时播放 100ms 不透明平推（10%/-8%），
 *    桌面端与手机一级底栏间瞬切，零多余过场延迟；遵循 prefers-reduced-motion。
 */
import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';
import { useLocation, useNavigationType } from 'react-router-dom';

export type Motion = 'push' | 'back' | 'none';

/** 二级页：话题页、专项详情页（含子页签）、子 Agent 页、用量页 */
const SECOND = /^\/(?:(?:topics|projects|subagents)\/[^/]+|usage(?:\/|$))/u;

/** 同一页判定：二级页按到 key 为止（如 /projects/p1 与 /projects/p1/graph 属于同一页，不触发推入动画） */
function pageOf(path: string): string {
  const m: RegExpMatchArray | null = path.match(/^\/(?:topics|projects|subagents)\/[^/]+/u);
  if (m) return m[0];
  const seg: string = path.split('/')[1] ?? '';
  return seg ? `/${seg}` : '/board';
}

function phoneDepth(path: string): number {
  if (path === '/' || path === '/board' || path === '/butler' || path === '/steward' || path === '/projects' || path === '/settings' || path === '/new' || path === '/search') {
    return 0;
  }
  return SECOND.test(path) ? 1 : 0;
}

/** 从 from 切到 to 的过场方向（纯函数，供单测） */
export function motionOf(from: string, to: string, backward: boolean, phone: boolean): Motion {
  if (!phone) return 'none';
  if (pageOf(from) === pageOf(to)) return 'none';
  const fromDepth: number = phoneDepth(from);
  const toDepth: number = phoneDepth(to);
  if (backward) return fromDepth > 0 || toDepth > 0 ? 'back' : 'none';
  if (toDepth > fromDepth) return 'push';
  if (toDepth < fromDepth) return 'back';
  if (toDepth > 0) return 'push';
  return 'none';
}

function historyIdx(): number | null {
  const idx: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
  return typeof idx === 'number' ? idx : null;
}

/** 手机二级页推入/推回时长（ms），起点不透明消除白闪 */
export const PUSH_MS = 100;

export const FRAMES: Record<Exclude<Motion, 'none'>, Keyframe[]> = {
  push: [{ transform: 'translate3d(10%,0,0)', opacity: 1 }, { transform: 'none', opacity: 1 }],
  back: [{ transform: 'translate3d(-8%,0,0)', opacity: 1 }, { transform: 'none', opacity: 1 }],
};

/** 手机二级页 100ms 方向滑入/滑出；桌面端无过场延迟 */
export function usePageMotion<T extends HTMLElement>(phone: boolean): RefObject<T | null> {
  const ref = useRef<T | null>(null);
  const loc = useLocation();
  const how = useNavigationType();
  const last = useRef<string>(loc.pathname);
  const lastIdx = useRef<number | null>(historyIdx());

  useLayoutEffect(() => {
    const from: string = last.current;
    last.current = loc.pathname;
    const idx: number | null = historyIdx();
    const backward: boolean = how === 'POP' && (idx === null || lastIdx.current === null ? true : idx < lastIdx.current);
    lastIdx.current = idx;
    const el: T | null = ref.current;
    if (!phone || !el || from === loc.pathname || typeof el.animate !== 'function') return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const m: Motion = motionOf(from, loc.pathname, backward, phone);
    if (m === 'none') return;
    if (typeof el.getAnimations === 'function') {
      for (const a of el.getAnimations()) {
        if (a.id === 'cv-page') a.cancel();
      }
    }
    const anim: Animation = el.animate(FRAMES[m], {
      duration: PUSH_MS,
      easing: 'cubic-bezier(.22,1,.36,1)',
    });
    anim.id = 'cv-page';
  }, [loc.pathname, how, phone]);

  return ref;
}

/** 聚焦输入框后的预收起窗口（ms）：键盘弹起前几帧即收起底栏与次要元素，若接外接键盘超窗则自动恢复 */
export const KB_PRE_MS = 600;

export function kbPreOpen(typing: boolean, sinceFocusMs: number): boolean {
  return typing && sinceFocusMs >= 0 && sinceFocusMs < KB_PRE_MS;
}

export interface KeyboardFitView {
  height: number;
  offsetTop: number;
  scale: number;
}

export interface KeyboardBaseline {
  width: number;
  height: number;
}

export interface KeyboardFitResult {
  open: boolean;
  height: string;
  top: string;
}

/** 维护无键盘基线高度（按视口宽度分桶，旋转或分屏宽度变化 >40px 重置基线） */
export function nextKeyboardBaseline(
  cur: KeyboardBaseline | null,
  innerWidth: number,
  innerHeight: number,
  vvHeight: number,
  allowShrink = false,
): KeyboardBaseline {
  const h: number = Math.max(innerHeight, vvHeight);
  if (!cur || Math.abs(cur.width - innerWidth) > 40) {
    return { width: innerWidth, height: h };
  }
  return { width: innerWidth, height: allowShrink ? h : Math.max(cur.height, h) };
}

/** 根据 visualViewport 与无键盘基线判定软键盘是否弹起（兼容 iOS visualViewport 与 Android adjustResize） */
export function keyboardFitState(
  typing: boolean,
  innerHeight: number,
  vv: KeyboardFitView,
  baselineHeight?: number,
): KeyboardFitResult {
  if (!typing || Math.abs(vv.scale - 1) >= 0.01) return { open: false, height: '', top: '' };
  const vvShrink: number = innerHeight - vv.height;
  const resizeShrink: number = baselineHeight && baselineHeight > 0 ? baselineHeight - vv.height : 0;
  const open: boolean = vvShrink > 80 || resizeShrink > 120;
  if (!open) return { open: false, height: '', top: '' };
  return {
    open: true,
    height: `${Math.round(vv.height)}px`,
    top: `${Math.round(Math.max(0, vv.offsetTop))}px`,
  };
}

export function isEditableTarget(el: EventTarget | null): boolean {
  if (!el || typeof el !== 'object') return false;
  const node = el as HTMLElement;
  if (node.isContentEditable) return true;
  const tag: string = typeof node.tagName === 'string' ? node.tagName.toUpperCase() : '';
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (tag === 'INPUT') {
    const type: string = String((node as HTMLInputElement).type || '').toLowerCase();
    return !['button', 'checkbox', 'radio', 'submit', 'reset', 'file', 'range', 'color'].includes(type);
  }
  return false;
}

let kbOpenState = false;
export const isKeyboardOpen = (): boolean => kbOpenState;

interface HostLike {
  classList: { add: (c: string) => void; remove: (c: string) => void };
  style: { setProperty: (k: string, v: string) => void; removeProperty: (k: string) => void };
}

interface RootLike {
  dataset: Record<string, string | undefined>;
  style: { setProperty: (k: string, v: string) => void; removeProperty: (k: string) => void };
}

/** 原子同步 .cv 的 kb-open、html[data-kb="1"]（--sa-b: 0px）与 --vvh/--vvt */
export function syncKeyboardHost(
  host: HostLike | null,
  root: RootLike | null,
  open: boolean,
  height = '',
  top = '',
): void {
  kbOpenState = open;
  if (root) {
    if (open) {
      root.dataset.kb = '1';
      if (height) root.style.setProperty('--vvh', height);
      else root.style.removeProperty('--vvh');
      if (top) root.style.setProperty('--vvt', top);
      else root.style.removeProperty('--vvt');
    } else {
      delete root.dataset.kb;
      root.style.removeProperty('--vvh');
      root.style.removeProperty('--vvt');
    }
  }
  if (!host) return;
  if (open) {
    host.classList.add('kb-open');
  } else {
    host.classList.remove('kb-open');
  }
}

/** 手机端软键盘同帧响应与视口对齐 Hook */
export function useKeyboardFit(phone: boolean, onKbChange?: (open: boolean) => void): void {
  const cbRef = useRef(onKbChange);
  cbRef.current = onKbChange;

  useEffect(() => {
    const host = (): HTMLElement | null => document.querySelector<HTMLElement>('.cv');
    const root = (): HTMLElement | null => document.documentElement;
    if (!phone) {
      syncKeyboardHost(host(), root(), false);
      cbRef.current?.(false);
      return undefined;
    }

    const vv: VisualViewport | null | undefined = window.visualViewport;
    const readView = (): KeyboardFitView => (
      vv
        ? { height: vv.height, offsetTop: vv.offsetTop, scale: vv.scale }
        : { height: window.innerHeight, offsetTop: 0, scale: 1 }
    );

    let baseline: KeyboardBaseline = nextKeyboardBaseline(null, window.innerWidth, window.innerHeight, readView().height, true);
    let last = '';
    let kbWas = false;
    let raf = 0;
    let settleTimer = 0;
    let preTimer = 0;
    let blurTimerA = 0;
    let blurTimerB = 0;
    let focusAt = -1;
    let sawShrunk = false;
    let folded = false;

    const notifyKb = (nextOpen: boolean): void => {
      if (nextOpen === kbWas) return;
      kbWas = nextOpen;
      cbRef.current?.(nextOpen);
      window.dispatchEvent(new CustomEvent('cv-kb', { detail: { open: nextOpen } }));
    };

    const clear = (): void => {
      const hadInline: boolean = last !== '' || kbWas;
      if (!hadInline && !isKeyboardOpen()) return;
      last = '';
      syncKeyboardHost(host(), root(), false);
      notifyKb(false);
      if (hadInline && (window.scrollY !== 0 || window.scrollX !== 0)) {
        window.scrollTo(0, 0);
      }
    };

    const apply = (): void => {
      raf = 0;
      const view: KeyboardFitView = readView();
      const typing: boolean = isEditableTarget(document.activeElement);
      const prevW: number = baseline.width;
      const rotated: boolean = Math.abs(prevW - window.innerWidth) > 40;
      baseline = nextKeyboardBaseline(baseline, window.innerWidth, window.innerHeight, view.height, false);

      if (!typing) {
        sawShrunk = false;
        folded = false;
        if (settleTimer) window.clearTimeout(settleTimer);
        settleTimer = window.setTimeout(() => {
          settleTimer = 0;
          if (!isEditableTarget(document.activeElement)) {
            const v: KeyboardFitView = readView();
            baseline = nextKeyboardBaseline(baseline, window.innerWidth, window.innerHeight, v.height, true);
          }
        }, 400);
      } else if (settleTimer) {
        window.clearTimeout(settleTimer);
        settleTimer = 0;
      }

      const st: KeyboardFitResult = keyboardFitState(typing, window.innerHeight, view, baseline.height);
      if (st.open) {
        sawShrunk = true;
        folded = false;
        const next = `${st.height}|${st.top}`;
        const el: HTMLElement | null = host();
        if (next !== last) {
          last = next;
          syncKeyboardHost(el, root(), true, st.height, st.top);
        } else {
          syncKeyboardHost(el, root(), true, st.height, st.top);
        }
        notifyKb(true);
        return;
      }

      if (typing && sawShrunk && !rotated) {
        folded = true;
      }

      const since: number = focusAt < 0 ? -1 : performance.now() - focusAt;
      if (!folded && kbPreOpen(typing, since)) {
        last = '';
        syncKeyboardHost(host(), root(), true);
        notifyKb(true);
        if (preTimer) window.clearTimeout(preTimer);
        preTimer = window.setTimeout(() => {
          preTimer = 0;
          fit();
        }, Math.max(16, KB_PRE_MS - since + 16));
        return;
      }
      clear();
    };

    const fit = (): void => {
      if (!raf) raf = window.requestAnimationFrame(apply);
    };

    // 同帧响应：点进输入框这一帧立刻挂 .kb-open 与 html[data-kb="1"]，不等待键盘动画结束再跳闪
    const onFocusIn = (e: FocusEvent): void => {
      if (isEditableTarget(e.target)) {
        focusAt = performance.now();
        sawShrunk = false;
        folded = false;
        if (preTimer) {
          window.clearTimeout(preTimer);
          preTimer = 0;
        }
        if (blurTimerA) {
          window.clearTimeout(blurTimerA);
          blurTimerA = 0;
        }
        if (blurTimerB) {
          window.clearTimeout(blurTimerB);
          blurTimerB = 0;
        }
        syncKeyboardHost(host(), root(), true);
        notifyKb(true);
      }
      fit();
    };

    // 失焦后 180ms + 360ms 双检，兜住 iOS 键盘收起动画末帧延迟
    const onFocusOut = (): void => {
      fit();
      if (blurTimerA) window.clearTimeout(blurTimerA);
      if (blurTimerB) window.clearTimeout(blurTimerB);
      blurTimerA = window.setTimeout(() => {
        blurTimerA = 0;
        fit();
      }, 180);
      blurTimerB = window.setTimeout(() => {
        blurTimerB = 0;
        fit();
      }, 360);
    };

    const onRecover = (): void => {
      if (document.visibilityState === 'hidden') return;
      fit();
    };

    vv?.addEventListener('resize', fit);
    vv?.addEventListener('scroll', fit);
    window.addEventListener('resize', fit);
    window.addEventListener('pageshow', onRecover);
    window.addEventListener('orientationchange', onRecover);
    document.addEventListener('visibilitychange', onRecover);
    document.addEventListener('focusin', onFocusIn);
    document.addEventListener('focusout', onFocusOut);
    fit();

    return () => {
      vv?.removeEventListener('resize', fit);
      vv?.removeEventListener('scroll', fit);
      window.removeEventListener('resize', fit);
      window.removeEventListener('pageshow', onRecover);
      window.removeEventListener('orientationchange', onRecover);
      document.removeEventListener('visibilitychange', onRecover);
      document.removeEventListener('focusin', onFocusIn);
      document.removeEventListener('focusout', onFocusOut);
      if (raf) window.cancelAnimationFrame(raf);
      if (settleTimer) window.clearTimeout(settleTimer);
      if (preTimer) window.clearTimeout(preTimer);
      if (blurTimerA) window.clearTimeout(blurTimerA);
      if (blurTimerB) window.clearTimeout(blurTimerB);
      clear();
    };
  }, [phone]);
}

/** 判断滚轮事件是否属于桌面触控板捏合缩放（ctrlKey + wheel） */
export function shouldPreventZoomWheel(e: { ctrlKey?: boolean }): boolean {
  return Boolean(e.ctrlKey);
}

/** 防止 iOS 捏合缩放与桌面触控板双指误缩放；保留键盘 Ctrl/Cmd +/- 浏览器缩放 */
export function useNoZoom(): void {
  useEffect(() => {
    const stop = (e: Event): void => e.preventDefault();
    const pinch = (e: WheelEvent): void => {
      if (shouldPreventZoomWheel(e)) e.preventDefault();
    };
    document.addEventListener('gesturestart', stop, { passive: false });
    document.addEventListener('gesturechange', stop, { passive: false });
    window.addEventListener('wheel', pinch, { passive: false });
    return () => {
      document.removeEventListener('gesturestart', stop);
      document.removeEventListener('gesturechange', stop);
      window.removeEventListener('wheel', pinch);
    };
  }, []);
}
