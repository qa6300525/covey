/**
 * 每窗格独立 38px 标签栏（VS Code Editor Groups 方案 A）与全局工作区快捷键：
 * - PaneTabBar：单屏即唯一顶栏，多屏每窗格各一条（零双层头、零 1..4 数字角标）；
 *   支持 T2004 降饱和轻彩 T 号胶囊、预览签双击转正不关闭、browser 标签预留、
 *   Base UI Menu 右键菜单、同组/跨组标签栏插入线拖拽与 28% 边缘劈分（单签不亮假蓝框）、
 *   右端按需「向右拆分」（仅本组 >=2 签且未满 4 格时出现）、临时最大化与统一「⋯」菜单。
 * - PaneShortcuts：桌面工作台挂载一次，负责 ⌥W/Ctrl+W、Ctrl+Tab、⌥1..9（仅当前聚焦组）、
 *   ⌥\、⌥方向键切焦、⌥⇧回车最大化、⌥⇧W 关组与按住 Option 显示数字角标。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useLocation, useNavigate, type NavigateOptions, type To } from 'react-router-dom';
import {
  Activity,
  Columns2,
  FileText,
  Folder,
  Globe,
  LayoutDashboard,
  LayoutTemplate,
  Maximize2,
  Merge,
  MessageSquarePlus,
  Minimize2,
  MoreHorizontal,
  Pin,
  Rows2,
  X,
} from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useSettings, useSnapshot, useSnapshotTier, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { useBrowserSnapshotLoaded, useBrowserTabHeaders } from '@client/src/hooks/use-browser';
import { cancelPendingGo, clearIntent, intentProps } from '@client/src/lib/navIntent';
import { followPointer, type PointerEndReason, type PointerSession } from '@client/src/lib/pointerSession';
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from '@/components/ui/menu';
import { Dot } from './ui';
import { parseDocKey, resolveDocDisplayMeta } from './docRoute';
import { getArtifactMeta, useDocCacheVersion } from './docCache';
import { getCanvasMeta } from './canvasStore';
import { ArtifactFileIcon } from './ArtifactIcon';
import { useNoteStore } from './noteStore';
import { pluginsSupported } from './plugins';
import { collectWorkbenchApps, type WorkbenchAppItem } from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { topicIndex } from './look.gen';
import { splitBrowserUrl } from './browserModel';
import { isQuickSwitchOpen } from './QuickSwitch.tsx';
import { groupTag } from './groups';
import { type ToneKey } from './lib';
import { openQuestionKeys, selectTopicView } from './topicSelectors';
import {
  isEditableElement,
  isInModalOverlay,
  isMacPlatform,
  isSettingsPath,
  isShortcutBlockedByIme,
  isTabHintTrigger,
  matchTabShortcut,
  mightBeWorkBarShortcut,
  shouldHealStaleComposing,
  tabId,
  tabShortcutBadge,
  tabShortcutHint,
  type WorkTab,
} from './workTabs';
import {
  activeTabOf,
  BOARD_TAB_ID,
  canMergeGroup,
  canSplitTo,
  closeOtherTabsInGroup,
  closePaneGroup,
  closePaneTab,
  closeTabsToRightInGroup,
  dragHoverAt,
  findLeaf,
  focusPaneGroup,
  isSplittableRoute,
  leafTargetOf,
  leavesOf,
  matchSplitShortcut,
  mergePaneGroup,
  MIN_SPLIT_VIEWPORT_W,
  moveFocusByDirection,
  moveFocusByDirectionPure,
  openTargetInGroup,
  paneFocusUrl,
  paneTargetId,
  paneTargetPath,
  promoteWorkTab,
  resolveShortcutActiveTabId,
  splitActiveGroupRight,
  splitTabFromGroup,
  toggleMaximizePaneGroup,
  usePaneLayout,
  useSplitDrag,
  useSplitViewport,
  visiblePanesOf,
  workTabToTarget,
  type PaneLayoutStateV2,
  type PaneLeaf,
  type PaneSlot,
  type PaneTarget,
  type SplitDragSession,
} from './splitLayout';
import { startSplitPointerDrag } from './SplitChrome';
import { SplitPaneMoreMenu } from './SplitPaneMoreMenu';

const DRAG_THRESHOLD = 6;
const SYNC_HINT_DELAY_MS = 250;
const MERGE_OVERFLOW_TIP = '合并后会超过 12 张，先关几张再合并';

/* ---------- Option/Alt 按住态共享存储（PaneShortcuts 写入，仅聚焦窗格标签栏显示 +1..+9 角标） ---------- */

let altHeldState = false;
const altListeners = new Set<() => void>();

function setAltHeldGlobal(next: boolean): void {
  if (altHeldState === next) return;
  altHeldState = next;
  altListeners.forEach((fn: () => void) => fn());
}

function useAltHeld(): boolean {
  return useSyncExternalStore(
    (cb: () => void) => {
      altListeners.add(cb);
      return () => altListeners.delete(cb);
    },
    () => altHeldState,
    () => false,
  );
}

/* ---------- 全局工作区与分屏快捷键（外壳挂载一次，不随窗格数重复注册） ---------- */

export const PaneShortcuts: React.FC = () => {
  const loc = useLocation();
  const nav = useNavigate();
  const split: PaneLayoutStateV2 = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  const visiblePanes: PaneSlot[] = useMemo(() => visiblePanesOf(split, viewportWidth), [split, viewportWidth]);
  const multiGroup: boolean = leavesOf(split.root).length > 1;
  const inSplitView: boolean = visiblePanes.length > 1;

  // 捕获阶段追踪输入法真实组字期（区分正在拼字候选 vs 中文输入法空闲态触发的 keyCode 229）
  const composingRef = useRef<boolean>(false);
  // Option+W 关签后极短窗口内拦截残余 '∑' 的 beforeinput 守护
  const sigmaGuardCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    const onStart = (): void => { composingRef.current = true; };
    const onEnd = (): void => { composingRef.current = false; };
    const onVis = (): void => {
      if (document.visibilityState !== 'visible') composingRef.current = false;
    };
    window.addEventListener('compositionstart', onStart, true);
    window.addEventListener('compositionend', onEnd, true);
    window.addEventListener('blur', onEnd);
    document.addEventListener('visibilitychange', onVis);
    return () => {
      composingRef.current = false;
      sigmaGuardCleanupRef.current?.();
      window.removeEventListener('compositionstart', onStart, true);
      window.removeEventListener('compositionend', onEnd, true);
      window.removeEventListener('blur', onEnd);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, []);

  const syncSplitUrl = useCallback((next: PaneLayoutStateV2, replace = false, leave = false): void => {
    const nextUrl: string | null = paneFocusUrl({ pathname: loc.pathname, search: loc.search, hash: loc.hash }, next, leave);
    if (nextUrl) void nav(nextUrl, replace && isSplittableRoute(loc.pathname) ? { replace: true } : undefined);
  }, [loc.pathname, loc.search, loc.hash, nav]);

  // 按住 Option/Alt 显示 +1..+9 角标：松键、失焦、切标签页或松开 Option 后的点击立刻清掉，杜绝 Alt+Tab 切窗卡死；
  // 按着 Option 的点击（Option+点链接旁边打开）不清：角标一收标签就变窄左移，松手落到别的元素上点击会落空
  const focusedTabCount: number = findLeaf(split.root, split.focusedGroupId)?.tabs.length ?? 0;
  useEffect(() => {
    if (isSettingsPath(loc.pathname) || focusedTabCount === 0) {
      setAltHeldGlobal(false);
      return undefined;
    }
    const clear = (): void => setAltHeldGlobal(false);
    const clearUnlessAlt = (e: PointerEvent): void => {
      if (!e.altKey) setAltHeldGlobal(false);
    };
    const onDown = (e: KeyboardEvent): void => {
      if (shouldHealStaleComposing(e, composingRef.current)) composingRef.current = false;
      if (e.ctrlKey || e.metaKey || e.shiftKey) {
        setAltHeldGlobal(false);
        return;
      }
      if (!e.altKey && e.key !== 'Alt') return;
      if (isShortcutBlockedByIme(e, composingRef.current)) {
        setAltHeldGlobal(false);
        return;
      }
      const editing: boolean = isEditableElement(e.target) || isEditableElement(document.activeElement);
      if (editing) {
        setAltHeldGlobal(false);
        return;
      }
      const inOverlay: boolean = isInModalOverlay(e.target, document) || isInModalOverlay(document.activeElement);
      if (inOverlay) {
        setAltHeldGlobal(false);
        return;
      }
      if (isTabHintTrigger(e, editing)) setAltHeldGlobal(true);
    };
    const onUp = (e: KeyboardEvent): void => {
      if (e.key === 'Alt' || !e.altKey) setAltHeldGlobal(false);
    };
    const onVis = (): void => {
      if (document.visibilityState !== 'visible') setAltHeldGlobal(false);
    };
    window.addEventListener('keydown', onDown);
    window.addEventListener('keyup', onUp);
    window.addEventListener('blur', clear);
    window.addEventListener('pointerdown', clearUnlessAlt, true);
    document.addEventListener('visibilitychange', onVis);
    return () => {
      window.removeEventListener('keydown', onDown);
      window.removeEventListener('keyup', onUp);
      window.removeEventListener('blur', clear);
      window.removeEventListener('pointerdown', clearUnlessAlt, true);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [loc.pathname, focusedTabCount]);

  useEffect(() => {
    setAltHeldGlobal(false);
  }, [loc.pathname]);

  useEffect(() => {
    const guardOptionSigma = (target: EventTarget | null): void => {
      sigmaGuardCleanupRef.current?.();
      const onBeforeInput = (ev: InputEvent): void => {
        const hitTarget: boolean = !target
          || ev.target === target
          || (target instanceof Node && ev.target instanceof Node && target.contains(ev.target));
        if (ev.data === '∑' && hitTarget) {
          ev.preventDefault();
          ev.stopPropagation();
          sigmaGuardCleanupRef.current?.();
        }
      };
      const timer: number = window.setTimeout(() => { sigmaGuardCleanupRef.current?.(); }, 80);
      sigmaGuardCleanupRef.current = () => {
        window.clearTimeout(timer);
        window.removeEventListener('beforeinput', onBeforeInput, true);
        sigmaGuardCleanupRef.current = null;
      };
      window.addEventListener('beforeinput', onBeforeInput, true);
    };

    const onKey = (e: KeyboardEvent): void => {
      if (e.defaultPrevented) return;
      if (shouldHealStaleComposing(e, composingRef.current)) composingRef.current = false;
      if (!mightBeWorkBarShortcut(e, mac)) return;
      if (isShortcutBlockedByIme(e, composingRef.current) || isQuickSwitchOpen() || isSettingsPath(loc.pathname)) return;
      const inOverlay: boolean = isInModalOverlay(e.target, document) || isInModalOverlay(document.activeElement);
      if (inOverlay) return;
      const editing: boolean = isEditableElement(e.target) || isEditableElement(document.activeElement);
      const splitAct = matchSplitShortcut(e, editing, mac);
      const canSplitHere: boolean = isSplittableRoute(loc.pathname) && (viewportWidth <= 0 || viewportWidth >= MIN_SPLIT_VIEWPORT_W);
      if (splitAct && canSplitHere) {
        if (splitAct.type === 'split-right') {
          e.preventDefault();
          syncSplitUrl(splitActiveGroupRight(), true);
          return;
        }
        if (splitAct.type === 'focus-dir') {
          if (inSplitView && moveFocusByDirectionPure(split, splitAct.dir) !== split) {
            e.preventDefault();
            syncSplitUrl(moveFocusByDirection(splitAct.dir), true);
          }
          return;
        }
        if (splitAct.type === 'toggle-maximize') {
          if (multiGroup) {
            e.preventDefault();
            syncSplitUrl(toggleMaximizePaneGroup(), true);
          }
          return;
        }
        if (splitAct.type === 'close-group') {
          if (multiGroup) {
            e.preventDefault();
            syncSplitUrl(closePaneGroup(split.focusedGroupId), true);
          }
          return;
        }
      }
      const targetPaneId: string | null =
        (e.target instanceof Element ? e.target.closest<HTMLElement>('[data-pane-id], [data-tabbar-group]')?.getAttribute('data-pane-id')
          ?? e.target.closest<HTMLElement>('[data-tabbar-group]')?.getAttribute('data-tabbar-group') : null)
        ?? (document.activeElement instanceof Element ? document.activeElement.closest<HTMLElement>('[data-pane-id], [data-tabbar-group]')?.getAttribute('data-pane-id')
          ?? document.activeElement.closest<HTMLElement>('[data-tabbar-group]')?.getAttribute('data-tabbar-group') : null)
        ?? null;
      const shortcutActiveId: string = resolveShortcutActiveTabId({
        pathname: loc.pathname,
        inSplitView,
        visiblePanes,
        focusedPaneId: split.focusedGroupId,
        targetPaneId,
      });
      const keyLeaf: PaneLeaf | undefined = (inSplitView && targetPaneId ? findLeaf(split.root, targetPaneId) : undefined)
        ?? findLeaf(split.root, split.focusedGroupId);
      const leafTabs: readonly WorkTab[] = keyLeaf?.tabs ?? [];
      const act = matchTabShortcut(e, leafTabs, shortcutActiveId, mac, editing, inOverlay);
      if (!act) return;
      e.preventDefault();
      if (act.type === 'close' && editing) e.stopPropagation();
      cancelPendingGo();
      clearIntent();
      if (act.type === 'switch') {
        const res = openTargetInGroup(workTabToTarget(act.tab), { groupId: keyLeaf?.id, flash: false });
        syncSplitUrl(res.state, false, true);
      } else {
        if (editing) {
          if (e.altKey) guardOptionSigma(e.target ?? document.activeElement);
          if (document.activeElement instanceof HTMLElement && isEditableElement(document.activeElement)) {
            document.activeElement.blur();
          }
        }
        syncSplitUrl(closePaneTab(tabId(act.tab), keyLeaf?.id), multiGroup);
      }
    };

    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [loc.pathname, mac, split, multiGroup, viewportWidth, inSplitView, visiblePanes, syncSplitUrl]);

  return null;
};

/* ---------- 单窗格 38px 标签栏 ---------- */

interface TabCtxMenuState {
  tab: WorkTab;
  x: number;
  y: number;
}

export interface PaneTabBarProps {
  leaf: PaneLeaf;
  focused: boolean;
  multiGroup: boolean;
  maximized: boolean;
  flashSeq?: number;
  /** 停在 /new、/search 等非分屏页时：仍展示聚焦组的标签栏，点击任意签即可离开该页回到对应窗格 */
  nonSplitPage?: boolean;
  style?: React.CSSProperties;
  paneNav?: (to: To | number, options?: NavigateOptions) => void;
  onSwitchProjectSub?: (sub: string) => void;
}

export const PaneTabBar: React.FC<PaneTabBarProps> = ({
  leaf,
  focused,
  multiGroup,
  maximized,
  flashSeq,
  nonSplitPage = false,
  style,
  paneNav,
  onSwitchProjectSub,
}) => {
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const tier: SnapshotTier = useSnapshotTier();
  const live: boolean = tier === 'live';
  const ops = useSettings().data?.data?.ops;
  const pluginsIdx = usePluginsIndex(pluginsSupported(ops), false);
  const appMap = useMemo(() => {
    const idxData = pluginsIdx.data?.data;
    const m = new Map<string, WorkbenchAppItem>();
    if (!idxData) return m;
    for (const a of collectWorkbenchApps(idxData, { includeInboxSource: true })) m.set(a.key, a);
    return m;
  }, [pluginsIdx.data?.data]);

  const [showSyncHint, setShowSyncHint] = useState<boolean>(false);
  useEffect(() => {
    if (!focused || live || !snap) {
      setShowSyncHint(false);
      return undefined;
    }
    const id: number = window.setTimeout(() => setShowSyncHint(true), SYNC_HINT_DELAY_MS);
    return () => window.clearTimeout(id);
  }, [focused, live, snap]);

  const split: PaneLayoutStateV2 = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const dragSession: SplitDragSession | null = useSplitDrag();
  const altHeld: boolean = useAltHeld();
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  const noteEntries = useNoteStore((s) => s.entries);
  const browserKeys = useMemo(
    () => leaf.tabs.filter((t: WorkTab) => t.type === 'browser').map((t: WorkTab) => t.browser?.boundTopicKey || t.key),
    [leaf.tabs],
  );
  const browserMetaMap = useBrowserTabHeaders(browserKeys);
  const browserLoaded: boolean = useBrowserSnapshotLoaded();
  useDocCacheVersion();

  const barRef = useRef<HTMLDivElement>(null);
  const stripRef = useRef<HTMLDivElement>(null);
  const [fade, setFade] = useState<{ left: boolean; right: boolean }>({ left: false, right: false });
  const [ctxMenu, setCtxMenu] = useState<TabCtxMenuState | null>(null);
  const [draggingTabId, setDraggingTabId] = useState<string | null>(null);

  // 拖拽真换了位、跨组移动或拖进了分屏：拦下松手后那一下 click（按下手抖几像素但没移动的照常算点击）
  const suppressClickRef = useRef<boolean>(false);
  // pointerdown 已完成切签时记下目标 id，拦下紧随其后的原生 Link click 防止重复入栈
  const pointerActivatedRef = useRef<string | null>(null);
  // 正在进行的拖拽收尾函数：卸载时立即取消，不留 window 监听和停靠浮层
  const dragCancelRef = useRef<(() => void) | null>(null);
  useEffect(() => () => dragCancelRef.current?.(), []);
  // 拖放等异步回调里始终对齐最新路由与快照，避免闭包读到拖拽开始前的旧地址或旧标题
  const locRef = useRef(loc);
  locRef.current = loc;
  const snapRef = useRef(snap);
  snapRef.current = snap;

  const topicMap = useMemo(() => {
    const m = new Map<string, SnapshotTopic>();
    for (const t of snap?.topics ?? []) m.set(t.key, t);
    return m;
  }, [snap?.topics]);

  const projectMap = useMemo(() => {
    const m = new Map<string, SnapshotProject>();
    for (const p of snap?.projects ?? []) m.set(p.key, p);
    return m;
  }, [snap?.projects]);

  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);

  const activeTab: WorkTab | null = activeTabOf(leaf);
  const activeTabId: string = nonSplitPage ? '' : leaf.activeTabId;
  const activeIdx: number = activeTab ? leaf.tabs.findIndex((t: WorkTab) => tabId(t) === tabId(activeTab)) : -1;
  const viewportAllowsSplit: boolean = viewportWidth <= 0 || viewportWidth >= MIN_SPLIT_VIEWPORT_W;
  const canSplitGroup: boolean = Boolean(!nonSplitPage && activeTab && viewportAllowsSplit && canSplitTo(split, activeTab, leaf.id));
  const canMerge: boolean = multiGroup && canMergeGroup(split, leaf.id);
  const mergeDisabledTip: string | undefined = multiGroup && !canMerge ? MERGE_OVERFLOW_TIP : undefined;

  const syncSplitUrl = useCallback((next: PaneLayoutStateV2, replace = false, leave = false): void => {
    const cur = locRef.current;
    const nextUrl: string | null = paneFocusUrl({ pathname: cur.pathname, search: cur.search, hash: cur.hash }, next, leave);
    if (nextUrl) void nav(nextUrl, replace && isSplittableRoute(cur.pathname) ? { replace: true } : undefined);
  }, [nav]);

  // 点击本组标签或看板：切到该签、聚焦本组；地址变化时走 push（保留浏览器后退），地址未变时不导航
  const activateTab = useCallback((target: PaneTarget): void => {
    cancelPendingGo();
    clearIntent();
    const cur = locRef.current;
    const res = openTargetInGroup(target, { groupId: leaf.id, flash: !focused });
    const nextUrl: string | null = paneFocusUrl({ pathname: cur.pathname, search: cur.search, hash: cur.hash }, res.state, true);
    if (nextUrl) void nav(nextUrl);
  }, [leaf.id, focused, nav]);

  const closeTabSynced = useCallback((id: string): void => {
    syncSplitUrl(closePaneTab(id, leaf.id), multiGroup);
  }, [leaf.id, multiGroup, syncSplitUrl]);

  // 左右溢出微渐隐状态同步
  const syncFade = useCallback((): void => {
    const el: HTMLDivElement | null = stripRef.current;
    if (!el) return;
    const left: boolean = el.scrollLeft > 2;
    const right: boolean = el.scrollWidth - el.clientWidth - el.scrollLeft > 2;
    setFade((prev) => (prev.left === left && prev.right === right ? prev : { left, right }));
  }, []);

  // 当前激活标签自动滚动进视野（拖拽中不抢滚动）
  useEffect(() => {
    if (!activeTabId || draggingTabId || !stripRef.current) return;
    const el: HTMLElement | null = stripRef.current.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(activeTabId)}"]`);
    el?.scrollIntoView({ inline: 'nearest', block: 'nearest' });
    syncFade();
  }, [activeTabId, draggingTabId, syncFade]);

  // 鼠标滚轮横向滑动标签条 + ResizeObserver 溢出渐隐监听
  useEffect(() => {
    const el: HTMLDivElement | null = stripRef.current;
    if (!el) return undefined;
    const onWheel = (e: WheelEvent): void => {
      const maxScroll: number = el.scrollWidth - el.clientWidth;
      if (maxScroll <= 1) return;
      if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && e.deltaY !== 0) {
        e.preventDefault();
        const scale: number = e.deltaMode === 1 ? 24 : e.deltaMode === 2 ? el.clientWidth : 1;
        el.scrollLeft += e.deltaY * scale;
        syncFade();
      }
    };
    const onScroll = (): void => {
      syncFade();
      setCtxMenu(null);
    };
    let roRaf = 0;
    const scheduleFade = (): void => {
      if (roRaf) return;
      roRaf = window.requestAnimationFrame(() => {
        roRaf = 0;
        syncFade();
      });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    el.addEventListener('scroll', onScroll, { passive: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(scheduleFade);
    ro?.observe(el);
    syncFade();
    return () => {
      el.removeEventListener('wheel', onWheel);
      el.removeEventListener('scroll', onScroll);
      ro?.disconnect();
      if (roRaf) window.cancelAnimationFrame(roRaf);
    };
  }, [leaf.tabs.length, syncFade]);

  // 路由切换或标签数变化时收起右键菜单
  useEffect(() => {
    setCtxMenu(null);
  }, [loc.pathname, leaf.tabs.length]);

  const onCloseBtn = (id: string, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    cancelPendingGo();
    clearIntent();
    closeTabSynced(id);
  };

  // 双击标签只把预览签转为常驻签（与 VS Code 一致），绝不关闭
  const onDoubleClickTab = (tb: WorkTab, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    promoteWorkTab(tb);
  };

  const onBarPointerDownCapture = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (focused || !multiGroup || e.button !== 0) return;
    const el = e.target as Element | null;
    if (el?.closest('.wt-x, .ptb-act, .sp-btn, .wt-tab')) return;
    syncSplitUrl(focusPaneGroup(leaf.id), true);
  };

  const onBarDoubleClick = (e: React.MouseEvent<HTMLDivElement>): void => {
    if (!multiGroup) return;
    const el = e.target as Element | null;
    if (el?.closest('.wt-tab, button, a, input')) return;
    e.preventDefault();
    syncSplitUrl(toggleMaximizePaneGroup(leaf.id), true);
  };

  // 统一指针拖拽：左键无修饰键、不在 × 上时按下即切签（避免松手滑到 × 或缝里丢点击）；6px 阈值防误触，
  // 开始拖拽即把预览签转常驻签；同组/跨组标签栏显示 2px 插入线，拖入窗格正文亮四周 28% 边缘蓝框（单签拖自己边缘不亮框）。
  // 全程交 followPointer 管收尾与指针捕获：经过跨站 iframe、切走窗口或又按一次都按取消干净收掉，不吞下一次点击
  const onTabPointerDown = (tb: WorkTab, tabLabel: string, e: React.PointerEvent<HTMLDivElement>): void => {
    if (e.button !== 0) return;
    const targetEl = e.target as HTMLElement | null;
    if (targetEl?.closest('.wt-x')) return;
    const id: string = tabId(tb);
    const paneTarget: PaneTarget = workTabToTarget(tb);
    // 仅鼠标和触控笔在按下时即切签，触屏仍等点击（避免横滑标签条找签时误切）
    if (e.pointerType !== 'touch' && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
      pointerActivatedRef.current = id;
      if (id !== activeTabId || !focused || nonSplitPage) {
        activateTab(paneTarget);
      }
    }
    const startX: number = e.clientX;
    const startY: number = e.clientY;
    let dockSession: ReturnType<typeof startSplitPointerDrag> | null = null;
    let session: PointerSession | null = null;

    const beginDock = (): void => {
      if (dockSession) return;
      if (tb.preview) promoteWorkTab(tb);
      suppressClickRef.current = true;
      setDraggingTabId(id);
      // 把指针抓在标签栏上：经过窗格里的 iframe（文档、应用、笔记）时停靠预览与插入线照样跟手，松手也收得到
      session?.capture(barRef.current);
      dockSession = startSplitPointerDrag({
        target: paneTarget,
        label: tabLabel,
        startX,
        startY,
        getSnap: () => snapRef.current,
        onCommitState: (next: PaneLayoutStateV2) => syncSplitUrl(next, false, true),
      });
    };

    const onMove = (ev: PointerEvent): void => {
      const bar: HTMLDivElement | null = barRef.current;
      if (!bar) return;
      if (!dockSession) {
        if (Math.hypot(ev.clientX - startX, ev.clientY - startY) < DRAG_THRESHOLD) return;
        cancelPendingGo();
        clearIntent();
        setCtxMenu(null);
        const barRect: DOMRect = bar.getBoundingClientRect();
        const outsideBar: boolean = ev.clientY > barRect.bottom + 8
          || ev.clientY < barRect.top - 8
          || ev.clientX < barRect.left - 8
          || ev.clientX > barRect.right + 8;
        const probe = dragHoverAt(paneTarget, ev.clientX, ev.clientY);
        // 只是按下时手抖超过 6px、既没移出标签栏也没越过另一张签的插入位：不启拖拽，照常算点击
        if (!outsideBar && !probe.tabInsert) return;
        beginDock();
      }
      // 标签栏左右边缘自动轻推横滚
      const strip: HTMLDivElement | null = stripRef.current;
      if (strip) {
        const sr: DOMRect = strip.getBoundingClientRect();
        if (ev.clientY >= sr.top - 4 && ev.clientY <= sr.bottom + 6) {
          if (ev.clientX < sr.left + 24 && strip.scrollLeft > 0) {
            strip.scrollLeft -= 10;
            syncFade();
          } else if (ev.clientX > sr.right - 24 && strip.scrollLeft < strip.scrollWidth - strip.clientWidth) {
            strip.scrollLeft += 10;
            syncFade();
          }
        }
      }
      dockSession?.move(ev.clientX, ev.clientY);
    };

    const finish = (reason: PointerEndReason): void => {
      dragCancelRef.current = null;
      if (dockSession) {
        dockSession.finish(reason !== 'up');
        dockSession = null;
      }
      setDraggingTabId(null);
      if (pointerActivatedRef.current === id) {
        if (reason === 'up') {
          window.setTimeout(() => {
            if (pointerActivatedRef.current === id) pointerActivatedRef.current = null;
          }, 0);
        } else {
          pointerActivatedRef.current = null;
        }
      }
      if (!suppressClickRef.current) return;
      // 正常松手拦下紧跟的那一下 click 再放开；取消没有尾随 click，立刻放开
      if (reason === 'up') {
        window.setTimeout(() => {
          suppressClickRef.current = false;
        }, 0);
      } else {
        suppressClickRef.current = false;
      }
    };

    session = followPointer(e.nativeEvent, { move: onMove, end: finish });
    dragCancelRef.current = (): void => {
      session?.stop();
      finish('cancel');
    };
  };

  const onTabLinkClick = (target: PaneTarget, e: React.MouseEvent): void => {
    if (suppressClickRef.current) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    const targetId: string = paneTargetId(target);
    if (pointerActivatedRef.current === targetId) {
      pointerActivatedRef.current = null;
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (!e.defaultPrevented && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey && e.button === 0) {
      e.preventDefault();
      e.stopPropagation();
      activateTab(target);
    }
  };

  const onTabContextMenu = (tb: WorkTab, e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    setCtxMenu({ tab: tb, x: e.clientX, y: e.clientY });
  };

  const keepClick = (e: React.MouseEvent): void => {
    if (e.button === 0) e.preventDefault();
  };

  // 右键菜单的虚拟定位锚点（交给 Base UI Menu.Positioner 自动避让视口边沿）
  const ctxAnchor = useMemo(() => (
    ctxMenu
      ? {
          getBoundingClientRect: () => ({
            x: ctxMenu.x,
            y: ctxMenu.y,
            left: ctxMenu.x,
            top: ctxMenu.y,
            right: ctxMenu.x,
            bottom: ctxMenu.y,
            width: 0,
            height: 0,
            toJSON: () => ({}),
          } as DOMRect),
        }
      : undefined
  ), [ctxMenu]);

  const ctxTab: WorkTab | null = ctxMenu?.tab ?? null;
  const ctxTabId: string = ctxTab ? tabId(ctxTab) : '';
  const ctxTabIdx: number = ctxTab ? leaf.tabs.findIndex((t: WorkTab) => tabId(t) === ctxTabId) : -1;
  const canSplitCtxTab: boolean = Boolean(!nonSplitPage && ctxTab && viewportAllowsSplit && canSplitTo(split, ctxTab, leaf.id));
  const showAltBadges: boolean = altHeld && focused;
  const tabInsert = dragSession?.tabInsert?.groupId === leaf.id ? dragSession.tabInsert : null;
  const showBoardTab: boolean = leaf.activeTabId === BOARD_TAB_ID;
  const canCloseBoardTab: boolean = leaf.tabs.length > 0 || multiGroup;

  const paneSlot: PaneSlot = useMemo(() => ({ id: leaf.id, target: leafTargetOf(leaf) }), [leaf]);

  const resolveTabVisual = (tb: WorkTab): {
    label: string;
    lead: React.ReactNode;
    code: React.ReactNode;
    extra: React.ReactNode;
    unread: boolean;
    extraCls?: string;
    tabStyle?: React.CSSProperties;
  } => {
    if (tb.type === 'activity') {
      const unreadAct: number = snap?.room_unread?.activity ?? 0;
      return {
        label: '全部动态',
        lead: <Activity className="wt-ic" aria-hidden="true" />,
        code: null,
        extra: unreadAct > 0 ? <span className="wt-act-num">{unreadAct > 99 ? '99+' : unreadAct}</span> : null,
        unread: unreadAct > 0,
      };
    }
    if (tb.type === 'new') {
      return {
        label: '新话题',
        lead: <MessageSquarePlus className="wt-ic" aria-hidden="true" />,
        code: null,
        extra: null,
        unread: false,
      };
    }
    if (tb.type === 'browser') {
      const boundKey: string = tb.browser?.boundTopicKey || tb.key;
      const liveMeta = browserMetaMap.get(boundKey);
      const boundTopic: SnapshotTopic | undefined = topicMap.get(boundKey);
      const sessionGone: boolean = browserLoaded && !liveMeta && Boolean(boundTopic);
      const ctrl = liveMeta?.control
        ?? (sessionGone ? 'watching' : (tb.browser?.control ?? (tb.browser?.controlMode === 'cua' ? 'agent' : 'watching')));
      const tier = liveMeta?.connTier ?? tb.browser?.connTier ?? 'progress';
      const dotTone: 'live' | 'progress' | 'warn' = tier === 'live' ? 'live' : tier === 'unconfigured' ? 'warn' : 'progress';
      const rawUrl: string = liveMeta?.url || tb.browser?.url || '';
      const host: string = splitBrowserUrl(rawUrl).empty ? '' : splitBrowserUrl(rawUrl).host;
      const label: string = liveMeta?.title || tb.title || host || '内置网页';
      const mode: 'cua' | 'human' = ctrl === 'agent' || tb.browser?.controlMode === 'cua' ? 'cua' : 'human';
      const extraCls: string = ctrl === 'agent'
        ? ' bt-tab-agent'
        : ctrl === 'need_human'
          ? ' bt-tab-need-human'
          : ctrl === 'human'
            ? ' bt-tab-human'
            : '';
      const tabStyle: React.CSSProperties | undefined = boundTopic?.number
        ? ({ '--bt-tab-fg': `var(--ui-tid-${topicIndex(boundTopic.number)}-fg)` } as React.CSSProperties)
        : undefined;
      return {
        label,
        lead: <Globe className="wt-ic" aria-hidden="true" />,
        code: boundTopic?.number ? <TopicBadge number={boundTopic.number} className="wt-code" /> : null,
        extra: boundTopic?.number ? (
          <span
            className={`bt-tab-dot is-${dotTone}`}
            title={dotTone === 'live' ? '直连实时' : dotTone === 'warn' ? '看进度 · 未配直连' : '看进度'}
            aria-hidden="true"
          />
        ) : (
          <span className={`wt-kind-pill ${mode}`}>{mode === 'cua' ? 'CUA' : '网页'}</span>
        ),
        unread: ctrl === 'need_human',
        extraCls,
        tabStyle,
      };
    }
    if (tb.type === 'doc') {
      const parsed = parseDocKey(tb.key);
      const artifactMeta = parsed?.docKind === 'artifact' ? getArtifactMeta(parsed.key) : undefined;
      const canvasMeta = parsed?.docKind === 'canvas' ? getCanvasMeta(parsed.key) : undefined;
      const noteLiveTitle: string | undefined = parsed?.docKind === 'note'
        ? noteEntries[`${parsed.scope}:${parsed.targetKey}`]?.meta?.feishu?.doc_title
        : undefined;
      const docMeta = resolveDocDisplayMeta(tb.key, snap, {
        docTitleOverride: parsed?.docKind === 'artifact'
          ? (artifactMeta?.name || tb.title)
          : parsed?.docKind === 'canvas'
            ? (canvasMeta?.caption || tb.title)
            : noteLiveTitle,
      });
      const lead: React.ReactNode = parsed?.docKind === 'artifact'
        ? <ArtifactFileIcon name={docMeta.title} ext={artifactMeta?.ext} className="wt-ic" />
        : parsed?.docKind === 'canvas'
          ? <LayoutTemplate className="wt-ic" aria-hidden="true" />
          : <FileText className="wt-ic" aria-hidden="true" />;
      return { label: docMeta.title, lead, code: null, extra: null, unread: false };
    }
    if (tb.type === 'app') {
      const app: WorkbenchAppItem | undefined = appMap.get(tb.key);
      return {
        label: app?.title ?? tb.title ?? tb.key,
        lead: <WorkbenchIcon name={app?.icon ?? 'grid'} className="wt-ic" />,
        code: null,
        extra: null,
        unread: false,
      };
    }
    if (tb.type === 'butler') {
      const bt: SnapshotTopic | undefined = snap?.butler_key ? topicMap.get(snap.butler_key) : undefined;
      const v = bt ? selectTopicView(bt, { qKeys, live }) : null;
      const showDot: boolean = Boolean(v && (v.waiting || v.stopped || v.stuck || v.doing || v.unreadResult));
      return {
        label: '管家',
        lead: showDot && v ? <Dot tone={v.tone} /> : <RoleAvatar name="butler" size={14} />,
        code: null,
        extra: null,
        unread: Boolean(v?.unreadResult),
      };
    }
    if (tb.type === 'project') {
      const p: SnapshotProject | undefined = projectMap.get(tb.key);
      const leadTopic: SnapshotTopic | undefined = p?.lead_topic_key ? topicMap.get(p.lead_topic_key) : undefined;
      const v = leadTopic ? selectTopicView(leadTopic, { qKeys, live }) : null;
      const showDot: boolean = Boolean(v && (v.waiting || v.stopped || v.stuck || v.doing || v.unreadResult));
      return {
        label: p?.title ?? tb.title ?? tb.key,
        lead: showDot && v ? <Dot tone={v.tone} /> : <Folder className="wt-ic" aria-hidden="true" />,
        code: null,
        extra: null,
        unread: Boolean(v?.unreadResult),
      };
    }
    const t: SnapshotTopic | undefined = topicMap.get(tb.key);
    const v = t ? selectTopicView(t, { qKeys, live }) : null;
    const tone: ToneKey = v ? v.tone : 'idle';
    const grp: string = t?.chat ? groupTag(t) : '';
    const title: string = t ? (grp ? `${grp} · ${t.title}` : t.title) : (tb.title ?? tb.key);
    return {
      label: title,
      lead: <Dot tone={tone} />,
      code: t?.number ? <TopicBadge number={t.number} className="wt-code" /> : null,
      extra: null,
      unread: Boolean(v?.unreadResult),
    };
  };

  return (
    <div
      ref={barRef}
      className={`ptb${focused ? ' is-focused' : ''}${multiGroup ? ' is-multi' : ''}${draggingTabId ? ' is-dragging' : ''}${showAltBadges ? ' alt-held' : ''}`}
      role="navigation"
      aria-label="窗格标签页"
      data-testid={`pane-tabbar-${leaf.id}`}
      data-tabbar-group={leaf.id}
      data-pane-focused={focused ? '1' : undefined}
      data-pane-flash={flashSeq ? String(flashSeq) : undefined}
      style={style}
      onDragStart={(e: React.DragEvent) => e.preventDefault()}
      onPointerDownCapture={onBarPointerDownCapture}
      onDoubleClick={onBarDoubleClick}
    >
      <div className={`wt-strip-wrap${fade.left ? ' fade-l' : ''}${fade.right ? ' fade-r' : ''}`}>
        <div
          className={`wt-strip${tabInsert && !tabInsert.anchorTabId ? ' is-empty-drop' : ''}`}
          ref={stripRef}
          role="tablist"
          aria-label="当前窗格已打开的标签"
        >
          {showBoardTab ? (
            <div
              key={BOARD_TAB_ID}
              data-tab-id={BOARD_TAB_ID}
              role="tab"
              aria-selected={activeTabId === BOARD_TAB_ID}
              className={`wt-tab wt-tab-board${activeTabId === BOARD_TAB_ID ? ' on' : ''}`}
              onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => {
                if (e.button !== 0 || e.pointerType === 'touch' || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                if ((e.target as HTMLElement | null)?.closest('.wt-x')) return;
                pointerActivatedRef.current = BOARD_TAB_ID;
                if (activeTabId !== BOARD_TAB_ID || !focused || nonSplitPage) {
                  activateTab({ kind: 'board' });
                }
                window.setTimeout(() => {
                  if (pointerActivatedRef.current === BOARD_TAB_ID) pointerActivatedRef.current = null;
                }, 0);
              }}
              onAuxClick={(e: React.MouseEvent) => {
                if (e.button === 1 && canCloseBoardTab) onCloseBtn(BOARD_TAB_ID, e);
              }}
            >
              <Link
                to="/"
                className="wt-link"
                title="看板"
                draggable={false}
                onMouseDown={keepClick}
                onClick={(e: React.MouseEvent<HTMLAnchorElement>) => onTabLinkClick({ kind: 'board' }, e)}
              >
                <span className="wt-lead"><LayoutDashboard className="wt-ic" aria-hidden="true" /></span>
                <span className="wt-lbl">看板</span>
              </Link>
              {canCloseBoardTab ? (
                <button
                  type="button"
                  className="wt-x"
                  aria-label="关闭看板"
                  title="关闭看板"
                  onMouseDown={(e: React.MouseEvent) => e.stopPropagation()}
                  onClick={(e: React.MouseEvent) => onCloseBtn(BOARD_TAB_ID, e)}
                >
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </div>
          ) : null}
          {leaf.tabs.map((tb: WorkTab, idx: number) => {
            const id: string = tabId(tb);
            const target: PaneTarget = workTabToTarget(tb);
            const to: string = paneTargetPath(target);
            const isOn: boolean = id === activeTabId;
            const isPreview: boolean = Boolean(tb.preview);
            const isDragging: boolean = draggingTabId === id;
            const shortcut: string = focused ? tabShortcutHint(idx, leaf.tabs.length, mac) : '';
            const previewNote: string = isPreview ? ' · 预览签 · 双击固定' : '';
            const badge: string = showAltBadges ? tabShortcutBadge(idx, leaf.tabs.length) : '';
            const insertCls: string = tabInsert && tabInsert.anchorTabId === id ? ` drop-${tabInsert.side}` : '';
            const vis = resolveTabVisual(tb);
            const ip = intentProps(to);
            return (
              <div
                key={id}
                data-tab-id={id}
                data-group-id={leaf.id}
                data-preview={isPreview ? '1' : undefined}
                role="tab"
                aria-selected={isOn}
                className={`wt-tab${isOn ? ' on' : ''}${isPreview ? ' is-preview' : ''}${isDragging ? ' dragging' : ''}${vis.unread ? ' unseen' : ''}${badge ? ' has-hint' : ''}${insertCls}${vis.extraCls ?? ''}`}
                style={vis.tabStyle}
                onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, vis.label, e)}
                onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                onAuxClick={(e: React.MouseEvent) => { if (e.button === 1) onCloseBtn(id, e); }}
              >
                <Link
                  to={to}
                  className="wt-link"
                  title={`${vis.label}${shortcut}${previewNote}`}
                  draggable={false}
                  onMouseDown={keepClick}
                  onDoubleClick={(e: React.MouseEvent) => onDoubleClickTab(tb, e)}
                  {...ip}
                  onClick={(e: React.MouseEvent<HTMLAnchorElement>) => {
                    onTabLinkClick(target, e);
                    if (!e.defaultPrevented) ip.onClick(e);
                  }}
                >
                  <span className="wt-lead">{vis.lead}</span>
                  {vis.code}
                  <span className="wt-lbl">{vis.label}</span>
                  {vis.extra}
                  {badge ? <span className="wt-sbadge" data-testid="wt-shortcut-badge" aria-hidden="true">{badge}</span> : null}
                </Link>
                <button
                  type="button"
                  className="wt-x"
                  aria-label={`关闭 ${vis.label}`}
                  title={`关闭（${mac ? '⌥W' : 'Alt+W'}）`}
                  onMouseDown={(e: React.MouseEvent) => e.stopPropagation()}
                  onClick={(e: React.MouseEvent) => onCloseBtn(id, e)}
                >
                  <X aria-hidden="true" />
                </button>
              </div>
            );
          })}
        </div>
      </div>

      <div className="ptb-acts">
        {showSyncHint ? (
          <span className="wt-sync" data-testid="work-tab-syncing" role="status" aria-live="polite">
            <span className="wt-sync-dot" aria-hidden="true" />
            正在同步…
          </span>
        ) : null}
        {canSplitGroup && activeTab ? (
          <button
            type="button"
            className="ptb-act"
            data-testid={`pane-split-right-${leaf.id}`}
            aria-label="向右拆分"
            title={`将当前标签向右拆分（${mac ? '⌥\\' : 'Alt+\\'}）`}
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              syncSplitUrl(splitTabFromGroup(activeTab, leaf.id, 'right'), true);
            }}
          >
            <Columns2 aria-hidden="true" />
          </button>
        ) : null}
        {multiGroup ? (
          <button
            type="button"
            className={`ptb-act${maximized ? ' is-on' : ''}`}
            data-testid={`pane-max-${leaf.id}`}
            aria-label={maximized ? '还原分屏' : '临时最大化此窗格'}
            title={maximized ? `还原分屏（${mac ? '⌥⇧回车' : 'Alt+Shift+回车'}）` : `临时最大化（${mac ? '⌥⇧回车' : 'Alt+Shift+回车'}）`}
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              syncSplitUrl(toggleMaximizePaneGroup(leaf.id), true);
            }}
          >
            {maximized ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
          </button>
        ) : null}
        {multiGroup ? (
          <SplitPaneMoreMenu
            pane={paneSlot}
            snap={snap}
            paneId={leaf.id}
            paneNav={paneNav}
            onSwitchProjectSub={onSwitchProjectSub}
            groupActions={{
              canSplit: canSplitGroup,
              onSplitRight: () => { if (activeTab) syncSplitUrl(splitTabFromGroup(activeTab, leaf.id, 'right'), true); },
              onSplitBottom: () => { if (activeTab) syncSplitUrl(splitTabFromGroup(activeTab, leaf.id, 'bottom'), true); },
              showMerge: multiGroup,
              canMerge,
              mergeDisabledReason: mergeDisabledTip,
              onMergeGroup: () => syncSplitUrl(mergePaneGroup(leaf.id), true),
              canCloseOthers: Boolean(activeTab && leaf.tabs.length > 1),
              onCloseOthers: () => { if (activeTab) syncSplitUrl(closeOtherTabsInGroup(leaf.id, tabId(activeTab)), true); },
              onCloseGroup: () => syncSplitUrl(closePaneGroup(leaf.id), true),
            }}
          />
        ) : (
          <Menu modal={false}>
            <MenuTrigger
              render={(
                <button
                  type="button"
                  className="ptb-act"
                  data-testid="work-tab-more"
                  aria-label="标签页操作"
                  title="标签页操作"
                />
              )}
            >
              <MoreHorizontal aria-hidden="true" />
            </MenuTrigger>
            <MenuContent align="end" side="bottom" sideOffset={4} data-testid="work-tab-menu">
              <MenuItem
                disabled={!canSplitGroup}
                hint={mac ? '⌥\\' : 'Alt+\\'}
                onClick={() => { if (activeTab) syncSplitUrl(splitTabFromGroup(activeTab, leaf.id, 'right'), true); }}
              >
                <Columns2 aria-hidden="true" />
                <span>向右拆分</span>
              </MenuItem>
              <MenuItem
                disabled={!canSplitGroup}
                onClick={() => { if (activeTab) syncSplitUrl(splitTabFromGroup(activeTab, leaf.id, 'bottom'), true); }}
              >
                <Rows2 aria-hidden="true" />
                <span>向下拆分</span>
              </MenuItem>
              <MenuSeparator />
              <MenuItem
                disabled={!activeTab || leaf.tabs.length <= 1}
                onClick={() => { if (activeTab) syncSplitUrl(closeOtherTabsInGroup(leaf.id, tabId(activeTab))); }}
              >
                <span>关闭其他标签</span>
              </MenuItem>
              <MenuItem
                disabled={activeIdx < 0 || activeIdx >= leaf.tabs.length - 1}
                onClick={() => { if (activeTab) syncSplitUrl(closeTabsToRightInGroup(leaf.id, tabId(activeTab))); }}
              >
                <span>关闭右侧标签</span>
              </MenuItem>
              <MenuItem
                tone="danger"
                disabled={leaf.tabs.length === 0}
                onClick={() => syncSplitUrl(closePaneGroup(leaf.id))}
              >
                <span>关闭全部标签</span>
              </MenuItem>
            </MenuContent>
          </Menu>
        )}
      </div>

      {/* 标签右键菜单（Base UI Menu，Portal 挂 .cv，非模态） */}
      <Menu
        open={Boolean(ctxMenu && ctxTab)}
        onOpenChange={(next: boolean) => { if (!next) setCtxMenu(null); }}
        modal={false}
      >
        <MenuContent
          anchor={ctxAnchor}
          positionMethod="fixed"
          side="bottom"
          align="start"
          sideOffset={2}
          data-testid="pane-tab-ctx-menu"
        >
          {ctxTab?.preview ? (
            <MenuItem
              hint="双击"
              onClick={() => {
                promoteWorkTab(ctxTab);
                setCtxMenu(null);
              }}
            >
              <Pin aria-hidden="true" />
              <span>固定为常驻签</span>
            </MenuItem>
          ) : null}
          <MenuItem
            disabled={!canSplitCtxTab}
            hint={mac ? '⌥\\' : 'Alt+\\'}
            onClick={() => {
              if (ctxTab) syncSplitUrl(splitTabFromGroup(ctxTab, leaf.id, 'right'), true);
              setCtxMenu(null);
            }}
          >
            <Columns2 aria-hidden="true" />
            <span>向右拆分</span>
          </MenuItem>
          <MenuItem
            disabled={!canSplitCtxTab}
            onClick={() => {
              if (ctxTab) syncSplitUrl(splitTabFromGroup(ctxTab, leaf.id, 'bottom'), true);
              setCtxMenu(null);
            }}
          >
            <Rows2 aria-hidden="true" />
            <span>向下拆分</span>
          </MenuItem>
          <MenuSeparator />
          <MenuItem
            hint={mac ? '⌥W' : 'Alt+W'}
            onClick={() => {
              if (ctxTabId) closeTabSynced(ctxTabId);
              setCtxMenu(null);
            }}
          >
            <X aria-hidden="true" />
            <span>关闭标签</span>
          </MenuItem>
          <MenuItem
            disabled={!ctxTab || leaf.tabs.length <= 1}
            onClick={() => {
              if (ctxTabId) syncSplitUrl(closeOtherTabsInGroup(leaf.id, ctxTabId), multiGroup);
              setCtxMenu(null);
            }}
          >
            <span>关闭其他标签</span>
          </MenuItem>
          <MenuItem
            disabled={ctxTabIdx < 0 || ctxTabIdx >= leaf.tabs.length - 1}
            onClick={() => {
              if (ctxTabId) syncSplitUrl(closeTabsToRightInGroup(leaf.id, ctxTabId), multiGroup);
              setCtxMenu(null);
            }}
          >
            <span>关闭右侧标签</span>
          </MenuItem>
          {multiGroup ? (
            <>
              <MenuItem
                disabled={!canMerge}
                title={mergeDisabledTip}
                onClick={() => {
                  syncSplitUrl(mergePaneGroup(leaf.id), true);
                  setCtxMenu(null);
                }}
              >
                <Merge aria-hidden="true" />
                <span>合并到相邻窗格</span>
              </MenuItem>
              {mergeDisabledTip ? (
                <div className="wt-menu-note" data-testid="pane-tab-ctx-merge-note" role="note">
                  {mergeDisabledTip}
                </div>
              ) : null}
            </>
          ) : null}
          <MenuSeparator />
          <MenuItem
            tone="danger"
            onClick={() => {
              syncSplitUrl(closePaneGroup(leaf.id), multiGroup);
              setCtxMenu(null);
            }}
          >
            <span>{multiGroup ? '关闭此窗格' : '关闭全部标签'}</span>
          </MenuItem>
        </MenuContent>
      </Menu>
    </div>
  );
};
