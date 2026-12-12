/* 点下就有反馈（T1081 navIntentStore）：侧栏、底栏的导航在 pointerdown 时先记下“要去哪”，被点的那一项当场高亮、主栏顶上亮一条细进度条，
 * 不等新页面渲染完（以前高亮读的是路由的位置，要等新页面整页画完才变，点了像没点）。到了（路由的位置对上了）、
 * 手指滑走（pointercancel，是在滚动）、按下后迟迟没有点击，都清掉。 */
import { create } from 'zustand';

export interface NavIntent {
  /** 要去的路径（不带查询串）；null 是没有 */
  to: string | null;
  /** down：按下了还没松开（可能是要滚动）；go：点了，等新页面 */
  phase: 'down' | 'go' | null;
  at: number;
  /** 点了以后 SLOW_MS 还没到（新页面慢）：这时才挂主栏顶的进度条（T1081 三期：快的切页不插拔进度条节点） */
  slow: boolean;
}

export const useNavIntentStore = create<NavIntent>(() => ({ to: null, phase: null, at: 0, slow: false }));

/** 按下多久没变成点击就当没点（手指按住在滚） */
const DOWN_EXPIRE_MS = 900;
/** 点了以后最多等多久（新页面再慢也不一直挂着进度条） */
const GO_EXPIRE_MS = 5000;
/** 点了以后多久还没到才挂进度条 */
export const SLOW_MS = 150;

let timer = 0;
let slowTimer = 0;
const listeners = new Set<(to: string) => void>();

function arm(ms: number): void {
  if (typeof window === 'undefined') return;
  if (timer) window.clearTimeout(timer);
  timer = window.setTimeout(() => {
    timer = 0;
    clearIntent();
  }, ms);
}

/** 只认路径部分 */
export const pathOf = (to: string): string => to.split(/[?#]/u)[0] || '/';

/** 按下了一个导航（还没松开） */
export function intendDown(to: string): void {
  const p: string = pathOf(to);
  useNavIntentStore.setState({ to: p, phase: 'down', at: Date.now(), slow: false });
  arm(DOWN_EXPIRE_MS);
}

/** 点了一个导航：通知想知道的人（预取让路） */
export function intendGo(to: string): void {
  const p: string = pathOf(to);
  const at: number = Date.now();
  useNavIntentStore.setState({ to: p, phase: 'go', at, slow: false });
  arm(GO_EXPIRE_MS);
  if (typeof window !== 'undefined') {
    if (slowTimer) window.clearTimeout(slowTimer);
    slowTimer = window.setTimeout(() => {
      slowTimer = 0;
      const s: NavIntent = useNavIntentStore.getState();
      if (s.phase === 'go' && s.at === at) useNavIntentStore.setState({ slow: true });
    }, SLOW_MS);
  }
  listeners.forEach((l: (to: string) => void) => l(p));
}

export function clearIntent(): void {
  if (typeof window !== 'undefined') {
    if (timer) window.clearTimeout(timer);
    if (slowTimer) window.clearTimeout(slowTimer);
  }
  timer = 0;
  slowTimer = 0;
  if (useNavIntentStore.getState().to !== null) useNavIntentStore.setState({ to: null, phase: null, at: 0, slow: false });
}

/* ---- 两阶段导航（T1081 三期）：点下去那一帧只画高亮（去向），下一帧（rAF + setTimeout 0）再真正切页 ----
 * 以前点击当帧同步挂整页（useTransitions={false}），INP 就是整页挂载、样式重算、排版的时间（手机“去回答”点击任务 333 毫秒）。
 * 现在点击这一帧只换高亮，浏览器先画出来，下一个任务再切页；连着点几个导航只跳最后一个。
 * Ctrl/⌘/Shift/Alt 点、中键、别处已 preventDefault 的照旧交给浏览器；前进后退不经过这里。外壳挂上时用 setNavigator 交来 navigate。
 * T1120 验收补：点的就是当前这一页时用 replace（不多压一条历史）；浏览器前进后退（popstate）、手指滑走、交给浏览器的点击，
 * 都把排着还没执行的那次切页取消（主线程忙时它晚到，会盖掉你后来的操作） */
export interface NavOpts {
  replace?: boolean;
}
let navTo: ((to: string, o?: NavOpts) => void) | null = null;
/** 已经挂过 popstate 监听的那个 window（只挂一次） */
let popWin: unknown = null;
export function setNavigator(f: ((to: string, o?: NavOpts) => void) | null): void {
  navTo = f;
  if (f && typeof window !== 'undefined' && popWin !== window && typeof window.addEventListener === 'function') {
    popWin = window;
    window.addEventListener('popstate', () => cancelPendingGo());
  }
}
/** 通过外壳注册的全局 navigate 跳转，不要求调用组件自身调用 useNavigate / useLocation */
export function navigateViaShell(to: string, opts?: NavOpts): boolean {
  const nav = navTo;
  if (!nav) return false;
  cancelPendingGo();
  nav(to, opts);
  return true;
}
/** 现在的地址（路径 + 查询串）；不在浏览器里是空串 */
const here = (): string => (typeof window === 'undefined' || !window.location ? '' : `${window.location.pathname}${window.location.search}`);
/** 要去的就是现在这一页（路径和查询串都一样）：切页用 replace，不多压一条历史 */
export const sameTarget = (to: string, current: string): boolean => !!current && to.split('#')[0] === current;
let goFrame = 0;
let goTimer = 0;
/** 取消还没执行的那次切页（又点了别的、手指滑走） */
export function cancelPendingGo(): void {
  if (typeof window === 'undefined') return;
  if (goFrame) window.cancelAnimationFrame(goFrame);
  if (goTimer) window.clearTimeout(goTimer);
  goFrame = 0;
  goTimer = 0;
}
/** 下一帧再做 go（先让浏览器把高亮画出来）；之前排着的取消，只做最后一次 */
function deferGo(go: () => void): void {
  cancelPendingGo();
  if (typeof window === 'undefined') {
    go();
    return;
  }
  goFrame = window.requestAnimationFrame(() => {
    goFrame = 0;
    goTimer = window.setTimeout(() => {
      goTimer = 0;
      go();
    }, 0);
  });
}
/** 是不是交给浏览器的点击（新标签页、下载、别处已处理） */
const passThrough = (e: { defaultPrevented?: boolean; metaKey?: boolean; ctrlKey?: boolean; shiftKey?: boolean; altKey?: boolean; button?: number }): boolean =>
  !!(e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || (e.button !== undefined && e.button !== 0));

/** 路由的位置变了：到了要去的地方（或去了别处）就清掉 */
export function settleIntent(pathname: string): void {
  const s: NavIntent = useNavIntentStore.getState();
  if (s.to === null) return;
  if (s.phase === 'go' || s.to === pathname) clearIntent();
}

/** 有人点了导航（预取队列用它取消排着的） */
export function onIntent(l: (to: string) => void): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}

/**
 * 一个导航项现在算不算“在这”：有去向时只看去向（被点的那项马上亮、原来那项马上灭），没有就看路由的位置。
 * match 判断一个路径是不是这一项
 */
export function useNavOn(match: (path: string) => boolean, pathname: string): boolean {
  return useNavIntentStore((s: NavIntent) => (s.to !== null ? match(s.to) : match(pathname)));
}

/** 导航链接要挂的几个事件：按下记去向，点了确认，手指滑走（在滚）清掉 */
export function intentProps(to: string): {
  onPointerDown: (e: { button?: number; pointerType?: string }) => void;
  onPointerCancel: () => void;
  onClick: (e: { defaultPrevented?: boolean; metaKey?: boolean; ctrlKey?: boolean; shiftKey?: boolean; altKey?: boolean; button?: number; preventDefault?: () => void }) => void;
} {
  return {
    onPointerDown: (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      intendDown(to);
    },
    onPointerCancel: () => {
      cancelPendingGo();
      clearIntent();
    },
    onClick: (e) => {
      if (passThrough(e)) {
        cancelPendingGo();
        clearIntent();
        return;
      }
      intendGo(to);
      // 外壳交来了 navigate：拦下链接自己的跳转，下一帧再跳（两阶段）；没交来（单测、外壳外）照旧让链接自己跳
      const nav = navTo;
      if (!nav) return;
      e.preventDefault?.();
      const replace: boolean = sameTarget(to, here());
      deferGo(() => nav(to, replace ? { replace: true } : undefined));
    },
  };
}

/** 不是链接、点了用 navigate 跳的按钮（看板卡片上的“去回答”“打开话题”）：按下就记去向（高亮、进度条），点了照旧跳 */
export function intentButton(to: string, go: () => void): {
  onPointerDown: (e: { button?: number }) => void;
  onPointerCancel: () => void;
  onClick: () => void;
} {
  return {
    onPointerDown: (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      intendDown(to);
    },
    onPointerCancel: () => {
      cancelPendingGo();
      clearIntent();
    },
    onClick: () => {
      intendGo(to);
      deferGo(go);
    },
  };
}
