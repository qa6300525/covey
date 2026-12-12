/** 切页的方向和软键盘（T1002 第二期，用户选的；T1081 收短）。
 *
 * 切页：手机上进有返回键的二级页（话题、专项详情）从右推入，返回从左推回来（0.14 秒、起点不透明，内容一出来就看得清）；
 * 底部标签栏之间（看板、大厅、专项、设置……）瞬切不动（以前淡入 0.18 秒，从全透明开始，点了要等它）；
 * 电脑上只做很轻的淡入。只动新页面（transform、透明度），旧页面照旧当场换掉：不拍快照、不依赖浏览器的 View Transitions，
 * 飞书内置浏览器、旧版 Safari 都一样。同一页里换页签（电脑上设置的各页、专项的简报和对话）不动；手机的设置首页是列表，点进一类算进二级页（T1022）。
 * 系统开了“减少动态效果”时不动。
 *
 * 软键盘：iOS（Safari、飞书内置浏览器）弹出键盘时不缩布局视口，只缩可视区，还会把整页往上推，页头被顶出屏幕；
 * 安卓 Chrome 默认也只缩可视区，输入框被键盘盖住。键盘开着（有输入框在打字、可视区比窗口矮一截、没在捏合缩放）时，
 * 把工作台的高和上沿对齐到可视区（--app-h、--app-top，feel.css），收起再还原。
 */
import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';
import { useLocation, useNavigationType } from 'react-router-dom';

type Motion = 'push' | 'back' | 'fade' | 'none';

/** 二级页：有返回键的话题页、专项详情、应用页（`/apps/<pluginId>/<entryId>`）与文档页（`/docs/*`） */
const SECOND = /^\/(?:(?:topics|projects)\/[^/]+|apps\/[^/]+\/[^/]+|docs\/.+)/u;

/** 手机二级全屏页：仅一级「消息」(`/lobby`) 与「看板」(`/`) 展示底部两标签，其余对话（管家、负责人、话题）、
 *  已装应用、文档页、设置、周期任务、搜索、新话题、专项一览与话题列表均为纯净无底栏二级页。 */
const PHONE_SECOND = /^\/(settings\/[^/]+|settings|butler|activity|topics|projects|apps|docs|schedules|search|new)(?=\/|$)/u;

/** 内置网页签详情页（独立正则，与上方固定二级页正则解耦，供手机隐藏底部标签栏与推入转场复用） */
const BROWSER_SECOND = /^\/browser\/[^/]+/u;

/** 同一页（不动）的判断用的“哪一页”：二级页按到 key 为止，一级页按第一段 */
function pageOf(path: string, phone: boolean): string {
  const m: RegExpMatchArray | null = path.match(SECOND) ?? path.match(BROWSER_SECOND) ?? (phone ? path.match(PHONE_SECOND) : null);
  return m ? m[0] : `/${path.split('/')[1] ?? ''}`;
}

const isSecond = (path: string, phone: boolean): boolean => SECOND.test(path) || BROWSER_SECOND.test(path) || (phone && PHONE_SECOND.test(path));

/** 手机页面层级深度：0 = 一级两标签主屏（`/`、`/lobby`），1 = 二级纯净页（对话、设置首页、搜索、列表），2 = 三级子页（设置分类页、文档页） */
function phoneDepth(path: string): number {
  if (path === '/' || path === '/lobby') return 0;
  if (/^\/(?:settings\/[^/]+|docs\/.+)/u.test(path)) return 2;
  return isSecond(path, true) ? 1 : 0;
}

/** 从 from 切到 to 怎么动（纯函数，单测见 web/scripts/page-motion.test.mjs）。backward：在历史记录里往回走（后退） */
export function motionOf(from: string, to: string, backward: boolean, phone: boolean): Motion {
  if (pageOf(from, phone) === pageOf(to, phone)) return 'none';
  if (!phone) return 'fade';
  const fromDepth: number = phoneDepth(from);
  const toDepth: number = phoneDepth(to);
  if (backward) return fromDepth > 0 || toDepth > 0 ? 'back' : 'none';
  if (toDepth > fromDepth) return 'push';
  // 从深一层往上走（返回键在没有上一页时跳到固定的上一级）也是“回去”
  if (toDepth < fromDepth) return 'back';
  if (toDepth > 0) return 'push';
  // 底栏一级页之间瞬切（配合保活池：切回去就是原来那一页）
  return 'none';
}

/** React Router 在 history.state 里记的第几条；拿不到是 null */
function historyIdx(): number | null {
  const idx: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
  return typeof idx === 'number' ? idx : null;
}

/** 二级页推入、推回多久（T1081：以前 260 毫秒、从 0.4 透明开始；二期再缩到 100 毫秒、只推 10%） */
export const PUSH_MS = 100;
/** 电脑切页淡入多久、从多透明开始（以前 120 毫秒、从全透明开始） */
export const FADE_MS = 90;
export const FRAMES: Record<Exclude<Motion, 'none'>, Keyframe[]> = {
  push: [{ transform: 'translate3d(10%,0,0)', opacity: 1 }, { transform: 'none', opacity: 1 }],
  back: [{ transform: 'translate3d(-8%,0,0)', opacity: 1 }, { transform: 'none', opacity: 1 }],
  fade: [{ opacity: 0.6 }, { opacity: 1 }],
};

/** 主栏换页时按方向动一下：挂在主栏上（`ref`），新页面画好、浏览器还没画这一帧之前起动画 */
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
    if (!el || from === loc.pathname || typeof el.animate !== 'function') return;
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const m: Motion = motionOf(from, loc.pathname, backward, phone);
    // 电脑上的 fade 不再真动（T1081 二期：以前每次切页给整块主栏跑 90 毫秒透明度动画，把主栏提成全屏合成层），电脑瞬切
    if (m === 'none' || (m === 'fade' && !phone)) return;
    for (const a of el.getAnimations()) if (a.id === 'cv-page') a.cancel();
    const a: Animation = el.animate(FRAMES[m], m === 'fade'
      ? { duration: FADE_MS, easing: 'ease-out' }
      : { duration: PUSH_MS, easing: 'cubic-bezier(.22,1,.36,1)' });
    a.id = 'cv-page';
  }, [loc.pathname, how, phone]);
  return ref;
}

const EDITABLE = 'input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=button]):not([type=submit]), textarea, select, [contenteditable=true], [contenteditable=""]';

/** 手机二级页（管家、话题、专项详情、设置、周期任务、搜索、新话题等）不画底部两标签栏，进入纯净全屏会话；
 *  仅一级主屏「消息」(`/lobby`) 与「看板」(`/`) 显示底栏两标签 */
export const hidePhoneTabs = (pathname: string): boolean => isSecond(pathname, true);

/** 聚焦输入框后多久之内，可视区还没变矮也先当键盘开着（iOS 键盘往上弹的那几帧可视区还是原来的高）：
 *  底栏、次要页头在点下去那一刻就收起，不等键盘弹完再跳一下；过了这么久键盘还没出来（接了实体键盘）就放回来 */
export const KB_PRE_MS = 600;

/** 键盘还没把可视区压矮时，要不要先按键盘开着处理（纯函数，单测见 web/scripts/page-motion.test.mjs） */
export function kbPreOpen(typing: boolean, sinceFocusMs: number): boolean {
  return typing && sinceFocusMs >= 0 && sinceFocusMs < KB_PRE_MS;
}

/** 页头返回键往哪走（Head.tsx）：站内有上一页就后退；从链接直接打开的（history.state.idx 是 0 或没有）换成页面给的上一级。
 *  换（replace）而不是压一页：从飞书卡片打开专项里的话题，压一页去专项页以后专项页的 idx 是 1，再按返回又退回话题，两页来回打转出不去 */
export function backStep(idx: unknown, fallback: string): { delta: number } | { to: string } {
  return typeof idx === 'number' && idx > 0 ? { delta: -1 } : { to: fallback };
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

/**
 * 维护无键盘基线高度（按视口宽度分桶，兼容屏幕旋转与分屏）：
 * - 宽度变化超过 40px（横竖屏旋转、左右分屏）时重置基线，避免误把横屏矮视口当成键盘；
 * - 同宽度下保留见过的最大高度（仅在未打字稳定后才允许下调），同时兜住 Android adjustResize 偶发早于 focusin 的一帧。
 */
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

/** 根据可视视口与无键盘基线推算软键盘是否弹起（兼容 iOS visualViewport 与 Android adjustResize；纯函数，供单测） */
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
  return { open: true, height: `${Math.round(vv.height)}px`, top: `${Math.round(Math.max(0, vv.offsetTop))}px` };
}

/** 当前是否处于手机软键盘打开态（含预收窗），供主壳渲染时同步保留 .kb-open 避免重渲染洗掉类 */
let kbOpenState = false;
export const isKeyboardOpen = (): boolean => kbOpenState;

/** 原子同步工作台与 html 根上的键盘状态与视口变量：退出时无条件清空 --app-h 与 --app-top */
export function syncKeyboardHost(
  host: HTMLElement | null,
  root: HTMLElement | null,
  open: boolean,
  height = '',
  top = '',
): void {
  kbOpenState = open;
  if (root) {
    if (open) root.dataset.kb = '1';
    else delete root.dataset.kb;
  }
  if (!host) return;
  if (open) {
    host.classList.add('kb-open');
    if (height) host.style.setProperty('--app-h', height);
    if (top) host.style.setProperty('--app-top', top);
  } else {
    host.classList.remove('kb-open');
    host.style.removeProperty('--app-h');
    host.style.removeProperty('--app-top');
  }
}

/** 键盘开着时工作台对齐可视区（只在手机布局）：兼容 iOS 与 Android adjustResize，同步挂 kb-open 收起底栏与次级导航 */
export function useKeyboardFit(phone: boolean): void {
  useEffect(() => {
    if (!phone) return undefined;
    const vv: VisualViewport | null | undefined = window.visualViewport;
    // 写在工作台（.cv）上，同步 html[data-kb="1"] 供安全区归零；一帧最多写一次，退出时原子清空内联高度
    const host = (): HTMLElement | null => document.querySelector<HTMLElement>('.cv');
    const root = (): HTMLElement | null => document.documentElement;
    const readView = (): KeyboardFitView => (
      vv ? { height: vv.height, offsetTop: vv.offsetTop, scale: vv.scale } : { height: window.innerHeight, offsetTop: 0, scale: 1 }
    );
    let baseline: KeyboardBaseline | null = nextKeyboardBaseline(null, window.innerWidth, window.innerHeight, readView().height, true);
    let last = '';
    let kbWas = false;
    let raf = 0;
    let settleTimer = 0;
    let preTimer = 0;
    let blurTimerA = 0;
    let blurTimerB = 0;
    // 最近一次聚焦输入框的时刻（kbPreOpen）：-1 是还没聚焦过
    let focusAt = -1;
    const notifyKb = (nextOpen: boolean): void => {
      if (nextOpen === kbWas) return;
      kbWas = nextOpen;
      window.dispatchEvent(new Event('cv-kb'));
    };
    const clear = (): void => {
      const hadInline: boolean = last !== '' || kbWas;
      if (!hadInline && !isKeyboardOpen()) return;
      last = '';
      syncKeyboardHost(host(), root(), false);
      notifyKb(false);
      // iOS 收起键盘后可能遗留视口顶起偏移，退出键盘态时立即归零
      if (hadInline && (window.scrollY !== 0 || window.scrollX !== 0)) {
        window.scrollTo(0, 0);
      }
    };
    const apply = (): void => {
      raf = 0;
      const view: KeyboardFitView = readView();
      const typing: boolean = !!document.activeElement?.matches?.(EDITABLE);
      baseline = nextKeyboardBaseline(baseline, window.innerWidth, window.innerHeight, view.height, false);
      if (settleTimer) {
        window.clearTimeout(settleTimer);
        settleTimer = 0;
      }
      // 未打字且视口变矮并稳定 400ms（例如竖屏分屏拖动）：同步下调基线，避免后续接外接键盘误判
      if (!typing && baseline.height - Math.max(window.innerHeight, view.height) > 40) {
        settleTimer = window.setTimeout(() => {
          settleTimer = 0;
          if (document.activeElement?.matches?.(EDITABLE)) return;
          const v: KeyboardFitView = readView();
          baseline = nextKeyboardBaseline(baseline, window.innerWidth, window.innerHeight, v.height, true);
        }, 400);
      }
      const st: KeyboardFitResult = keyboardFitState(typing, window.innerHeight, view, baseline.height);
      if (!st.open) {
        const since: number = focusAt < 0 ? -1 : performance.now() - focusAt;
        if (kbPreOpen(typing, since)) {
          // 键盘还在往上弹：保持 kb-open 但不残留旧的内联高度，到点复检
          const el: HTMLElement | null = host();
          if (last) {
            last = '';
            el?.style.removeProperty('--app-h');
            el?.style.removeProperty('--app-top');
          }
          syncKeyboardHost(el, root(), true);
          notifyKb(true);
          if (preTimer) window.clearTimeout(preTimer);
          preTimer = window.setTimeout(() => { preTimer = 0; fit(); }, KB_PRE_MS - since + 16);
          return;
        }
        clear();
        return;
      }
      const next = `${st.height}|${st.top}`;
      const el: HTMLElement | null = host();
      if (!el) return;
      if (next !== last) {
        last = next;
        syncKeyboardHost(el, root(), true, st.height, st.top);
      } else {
        syncKeyboardHost(el, root(), true);
      }
      notifyKb(true);
    };
    const fit = (): void => {
      if (!raf) raf = window.requestAnimationFrame(apply);
    };
    // 点进输入框的那一刻就收起底栏和次要页头（同一帧，不等可视区变矮）：键盘弹起的第一帧对话区就是收好的样子
    const focusIn = (e: FocusEvent): void => {
      const t: EventTarget | null = e.target;
      if (t instanceof Element && t.matches(EDITABLE)) {
        focusAt = performance.now();
        if (preTimer) {
          window.clearTimeout(preTimer);
          preTimer = 0;
        }
        syncKeyboardHost(host(), root(), true);
        notifyKb(true);
      }
      fit();
    };
    // 失焦后补两次延时复检，兜住 iOS 键盘动画末帧延迟回落
    const focusOut = (): void => {
      fit();
      if (blurTimerA) window.clearTimeout(blurTimerA);
      if (blurTimerB) window.clearTimeout(blurTimerB);
      blurTimerA = window.setTimeout(() => { blurTimerA = 0; fit(); }, 180);
      blurTimerB = window.setTimeout(() => { blurTimerB = 0; fit(); }, 360);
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
    document.addEventListener('focusin', focusIn);
    document.addEventListener('focusout', focusOut);
    fit();
    return () => {
      vv?.removeEventListener('resize', fit);
      vv?.removeEventListener('scroll', fit);
      window.removeEventListener('resize', fit);
      window.removeEventListener('pageshow', onRecover);
      window.removeEventListener('orientationchange', onRecover);
      document.removeEventListener('visibilitychange', onRecover);
      document.removeEventListener('focusin', focusIn);
      document.removeEventListener('focusout', focusOut);
      if (raf) window.cancelAnimationFrame(raf);
      if (settleTimer) window.clearTimeout(settleTimer);
      if (preTimer) window.clearTimeout(preTimer);
      if (blurTimerA) window.clearTimeout(blurTimerA);
      if (blurTimerB) window.clearTimeout(blurTimerB);
      clear();
    };
  }, [phone]);
}

/** 不让整页缩放（用户反馈：“我能放大缩小，感觉页面还在动”）。入口 HTML 的 viewport 已写 user-scalable=no（飞书内置浏览器认），
 *  html 的 touch-action 只留滑动（安卓 Chrome 认）；这里补两处它们管不到的：iOS Safari 不理 user-scalable，捏合时会发它自己的
 *  gesturestart/gesturechange，拦掉就不放大；电脑上触控板两指捏合在浏览器里是带 Ctrl 的滚轮，拦掉就不缩放整页。
 *  键盘的 Ctrl/⌘ 加减号是浏览器自己的缩放，不拦（看不清时还能用）。 */
export function useNoZoom(): void {
  useEffect(() => {
    const stop = (e: Event): void => e.preventDefault();
    const pinch = (e: WheelEvent): void => {
      if (e.ctrlKey) e.preventDefault();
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
