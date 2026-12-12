/**
 * 窗格分组上下文与隔离路由 / 导航 Hook：
 * - 手机端与非分屏页默认使用 fallback（聚焦态 = true，直通 react-router）；
 * - 桌面端由 KeepAlivePool 为每个可见窗格分组注入它的分组 id、聚焦状态、位置与组内导航，
 *   并在当前窗格根节点作用域内执行滚动定位与元素查询，彻底消除全局 DOM 单例冲突。
 *   页面在组内导航到别的页，会在同一组里开一张新标签（已在别组打开的就切过去）。
 */
import React, { createContext, useCallback, useContext, useEffect, useSyncExternalStore } from 'react';
import { useLocation, useNavigate, type Location, type NavigateOptions, type To } from 'react-router-dom';
import type { PaneCorner, PaneTarget } from './splitLayout';
import { scrollBehavior } from './scrollMotion';

export interface PaneContextValue {
  /** 所在窗格分组的稳定 id（手机端与非分屏页为 'main'，桌面为 splitLayout 里的分组 id，如 'g1'） */
  paneId: string;
  /** 分组在可见分组里按阅读顺序（左到右、上到下）的 1-based 序号（单屏为 1） */
  paneIndex: number;
  /** 当前是否几个分组并排（含临时最大化其中一格） */
  inSplit: boolean;
  /** 是否为当前聚焦窗格（非聚焦可见窗格为 false，屏蔽 Esc / 自动已读 / 强抢滚动） */
  isFocused: boolean;
  /** 是否在当前屏幕中可见（与 KeepAlivePool 保活显隐一致） */
  isVisible: boolean;
  /** 是否为二叉树里唯一贴着舞台右下角的分组（托管态水印避让依据） */
  corner: PaneCorner;
  /** 当前窗格根节点 DOM 引用（供 data-question-anchor 等窗格内查询） */
  paneRootRef: React.RefObject<HTMLDivElement | null>;
  /** 在本窗格内导航（若提供，切路由仅更新本窗格并在聚焦时同步地址栏） */
  navigateInPane?: (to: To | number, options?: NavigateOptions) => void;
  /** 在旁边打开（Option+点击 / ⌘K 送分屏 / 会话转管家）：返回是否真的在另一侧可见分屏中打开 */
  openInSplit?: (target: PaneTarget) => boolean;
}

const DEFAULT_REF: React.RefObject<HTMLDivElement | null> = { current: null };

export const DEFAULT_PANE_CONTEXT: PaneContextValue = {
  paneId: 'main',
  paneIndex: 1,
  inSplit: false,
  isFocused: true,
  isVisible: true,
  corner: 'bottom-right',
  paneRootRef: DEFAULT_REF,
};

export const PaneContext = createContext<PaneContextValue>(DEFAULT_PANE_CONTEXT);

export const usePaneContext = (): PaneContextValue => useContext(PaneContext);

export const usePaneId = (): string => useContext(PaneContext).paneId;

export const usePaneFocused = (): boolean => useContext(PaneContext).isFocused;

export const usePaneInSplit = (): boolean => useContext(PaneContext).inSplit;

export const usePaneRootRef = (): React.RefObject<HTMLDivElement | null> => useContext(PaneContext).paneRootRef;

/** 窗格隔离的 location：由于 KeepAlivePool 为每个窗格包了独立的 UNSAFE_LocationContext，直接返回本窗格路由位置 */
export const usePaneLocation = (): Location => useLocation();

/** 窗格隔离的 navigate：在分屏内优先调用窗格局部导航，单屏与手机端直接透传 react-router navigate */
export function usePaneNavigate(): (to: To | number, options?: NavigateOptions) => void {
  const routerNav = useNavigate();
  const { navigateInPane } = useContext(PaneContext);
  return useCallback(
    (to: To | number, options?: NavigateOptions): void => {
      if (navigateInPane) {
        navigateInPane(to, options);
        return;
      }
      if (typeof to === 'number') {
        void routerNav(to);
      } else {
        void routerNav(to, options);
      }
    },
    [navigateInPane, routerNav],
  );
}

/** 在指定窗格根节点内查找待答问题锚点并平滑滚入视野：低于视口时居中完整露出，高于视口时从顶部起读不裁切 */
export function scrollPaneToQuestion(root?: ParentNode | null): boolean {
  const scope: ParentNode | null = root ?? (typeof document !== 'undefined' ? document : null);
  if (!scope) return false;
  const el: HTMLElement | null = scope.querySelector<HTMLElement>('[data-question-anchor="1"]');
  if (!el) return false;
  const feed: HTMLElement | null = el.closest<HTMLElement>('.feed');
  if (!feed) {
    el.scrollIntoView({ block: 'nearest', behavior: scrollBehavior() });
    return true;
  }
  const elRect: DOMRect = el.getBoundingClientRect();
  const feedRect: DOMRect = feed.getBoundingClientRect();
  const elTopInFeed: number = feed.scrollTop + (elRect.top - feedRect.top);
  const pad = 16;
  const targetTop: number = elRect.height <= feed.clientHeight - pad * 2
    ? elTopInFeed - Math.max(pad, Math.round((feed.clientHeight - elRect.height) / 2))
    : elTopInFeed - pad;
  feed.scrollTo({ top: Math.max(0, targetTop), behavior: scrollBehavior() });
  return true;
}

/** 在指定窗格根节点内查找最后一个恢复操作按钮区并平滑滚入视野 */
export function scrollPaneToRecover(root?: ParentNode | null): boolean {
  const scope: ParentNode | null = root ?? (typeof document !== 'undefined' ? document : null);
  if (!scope) return false;
  const nodes: NodeListOf<HTMLElement> = scope.querySelectorAll<HTMLElement>('.rc-btns');
  const last: HTMLElement | undefined = nodes.length ? nodes[nodes.length - 1] : undefined;
  if (!last) return false;
  last.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
  return true;
}

/**
 * 窗格隔离的声明式重定向（替代分屏态里的 <Navigate>）：
 * 仅通过 usePaneNavigate 更新本窗格自身路由，避免非聚焦窗格改写顶层 URL 劫持聚焦格。
 */
export const PaneRedirect: React.FC<{ to: To; replace?: boolean }> = ({ to, replace = true }) => {
  const nav = usePaneNavigate();
  const key: string = typeof to === 'string'
    ? to
    : `${to.pathname ?? ''}${to.search ?? ''}${to.hash ?? ''}`;
  useEffect(() => {
    nav(to, { replace });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, replace, nav]);
  return null;
};

/** 话题页向所在分屏窗格头暴露的轻量命令桥（仅在分屏激活时登记，卸载即清理） */
export interface TopicPaneActions {
  topicKey: string;
  drawerCount: string;
  headActionLabel: string | null;
  openDrawer: () => void;
  onInvite: () => void;
  runHeadAction: (() => void) | null;
  noteOpen?: boolean;
  noteUnsentCount?: number;
  toggleNote?: () => void;
}

const topicPaneBridge = new Map<string, TopicPaneActions>();
const topicPaneListeners = new Set<() => void>();

function notifyTopicPaneBridge(): void {
  topicPaneListeners.forEach((fn: () => void) => fn());
}

export function setTopicPaneActions(paneId: string, actions: TopicPaneActions | null): void {
  const prev: TopicPaneActions | undefined = topicPaneBridge.get(paneId);
  if (!actions) {
    if (!prev) return;
    topicPaneBridge.delete(paneId);
    notifyTopicPaneBridge();
    return;
  }
  if (
    prev
    && prev.topicKey === actions.topicKey
    && prev.drawerCount === actions.drawerCount
    && prev.headActionLabel === actions.headActionLabel
    && prev.openDrawer === actions.openDrawer
    && prev.onInvite === actions.onInvite
    && prev.runHeadAction === actions.runHeadAction
    && prev.noteOpen === actions.noteOpen
    && prev.noteUnsentCount === actions.noteUnsentCount
    && prev.toggleNote === actions.toggleNote
  ) {
    return;
  }
  topicPaneBridge.set(paneId, actions);
  notifyTopicPaneBridge();
}

export function useTopicPaneActions(paneId: string): TopicPaneActions | null {
  return useSyncExternalStore(
    (cb: () => void) => {
      topicPaneListeners.add(cb);
      return () => {
        topicPaneListeners.delete(cb);
      };
    },
    () => topicPaneBridge.get(paneId) ?? null,
    () => null,
  );
}
