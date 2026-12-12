/**
 * 弹层的两条共用规矩（components/ui 的 Popover、Menu、Select、Dialog、Drawer、Tooltip 都走这里）：
 *
 * 1. 挂在 .cv 里：Portal 挂到工作台根 .cv 上，弹层读得到 .cv / .cv.light 的令牌、跟着切深浅色；挂在 body 上就只剩 :root 那一套。
 * 2. 失活就关：保活池（lib/keepAlive.tsx）把这一页藏起来（切走路由、换了窗格）时，开着的弹层用 Base UI 自己的 close()
 *    关上、播完退场后卸掉，调用方的 onOpenChange(false) 照常被调到，受控的调用方借此把自己的状态复位。以前进度抽屉只看自己的
 *    open，切走以后遮罩还盖在别的页上、挡住所有点击。
 *
 * 不替调用方接管 open：组件包一层再把 Base UI 改成受控，点菜单项时父组件同时重画，弹层会停在退场状态不卸载（Base UI 1.9 实测）。
 * 所以 open、defaultOpen、onOpenChange 原样传下去，这里只多挂一个 actionsRef，记下开没开。
 */
import { createElement, useCallback, useEffect, useRef, type ReactElement, type RefObject } from 'react';
import { useInRouterContext, useLocation } from 'react-router-dom';
import { usePaneActive } from '@client/src/lib/keepAlive';

/**
 * 弹层挂在哪：页面上的工作台根 .cv；没有（单独渲染、测试）时退回 body。给 Base UI 的是一个现读的 ref：Base UI 在挂上以后
 * （layout effect 里）才读 current，那时 .cv 一定已经在页面上。直接在渲染时查 .cv 不行：和 .cv 同一次首屏渲染出来的弹层，
 * 查的时候 .cv 还没挂到页面上，会落到 body。
 */
export const cvContainer: RefObject<HTMLElement | null> = Object.freeze({
  get current(): HTMLElement | null {
    if (typeof document === 'undefined') return null;
    return document.querySelector<HTMLElement>('.cv') ?? document.body;
  },
}) as RefObject<HTMLElement | null>;

/** Base UI 各弹层 Root 的命令式动作里，这里用到的那一个 */
export interface CloseActions {
  close: () => void;
}

export interface PaneCloseOptions<D, A extends CloseActions> {
  open?: boolean;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean, details: D) => void;
  actionsRef?: RefObject<A | null>;
}

/**
 * 所在页失活就关：返回给 Base UI Root 的 onOpenChange（记下开没开再转给调用方）和 actionsRef（调用方给了就用它的）。
 * 失活那一刻若开着，调 actionsRef.close()；回到这一页不会自己再打开。
 */
export function usePaneClose<D, A extends CloseActions>({ open, defaultOpen = false, onOpenChange, actionsRef }: PaneCloseOptions<D, A>): {
  onOpenChange: (open: boolean, details: D) => void;
  actionsRef: RefObject<A | null>;
} {
  const active: boolean = usePaneActive();
  const own = useRef<A | null>(null);
  const ref: RefObject<A | null> = actionsRef ?? own;
  const isOpen = useRef<boolean>(open ?? defaultOpen);
  if (open !== undefined) isOpen.current = open;
  const change = useCallback(
    (next: boolean, details: D): void => {
      isOpen.current = next;
      onOpenChange?.(next, details);
    },
    [onOpenChange],
  );
  useEffect(() => {
    if (!active && isOpen.current) ref.current?.close();
  }, [active, ref]);
  return { onOpenChange: change, actionsRef: ref };
}

/** 仅在 Router 内观察 pathname + search 变化，用于壳层弹层或同实例路由/参数切换时自动关闭 */
function RouteCloseWatcher({ open, onClose }: { open: boolean; onClose: () => void }): null {
  const { pathname, search } = useLocation();
  const routeKey: string = `${pathname}${search}`;
  const openedAt = useRef<string | null>(null);
  const closeRef = useRef<() => void>(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) {
      openedAt.current = null;
      return;
    }
    if (openedAt.current === null) {
      openedAt.current = routeKey;
      return;
    }
    if (openedAt.current !== routeKey) {
      openedAt.current = routeKey;
      closeRef.current();
    }
  }, [open, routeKey]);
  return null;
}

/** 在 React Router 内时监听 pathname 变化并自动关闭打开中的弹层；脱离 Router 渲染（单测等）时静默跳过 */
export function RouteCloseGuard({ open, onClose }: { open: boolean; onClose: () => void }): ReactElement | null {
  const inRouter: boolean = useInRouterContext();
  if (!inRouter || !open) return null;
  return createElement(RouteCloseWatcher, { open, onClose });
}
