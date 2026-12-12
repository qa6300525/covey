/**
 * 每窗格独立 38px 标签栏（VS Code Editor Groups 方案 A）与全局工作区快捷键：
 * - PaneTabBar：单屏即唯一顶栏，多屏每窗格各一条（零双层头、零 1..4 数字角标）；
 *   支持 T2004 降饱和轻彩 T 号胶囊、预览签双击转正不关闭、browser 标签预留、
 *   Base UI Menu 右键菜单、同组/跨组标签栏插入线拖拽与 28% 边缘劈分（单签不亮假蓝框）、
 *   右端按需「向右拆分」（仅本组 >=2 签且未满 4 格时出现）、临时最大化与统一「⋯」菜单。
 * - PaneShortcuts：桌面工作台挂载一次，负责 ⌥W/Ctrl+W、Ctrl+Tab、⌥1..9（仅当前聚焦组）、
 *   ⌥\、⌥方向键切焦、⌥⇧回车最大化、⌥⇧W 关组与按住 Option 显示数字角标。
 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { Link, useLocation, useNavigate, type NavigateOptions, type To } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  Activity,
  BookmarkCheck,
  Columns2,
  FileText,
  Folder,
  Globe,
  LayoutDashboard,
  LayoutTemplate,
  Lock,
  LockOpen,
  Maximize2,
  Merge,
  MessageSquarePlus,
  Minimize2,
  MoreHorizontal,
  RotateCcw,
  Rows2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { SNAPSHOT_KEY } from '@client/src/hooks/query-shared';
import { useSettings, useSnapshot, useSnapshotTier, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { useBrowserSnapshotLoaded, useBrowserTabHeaders } from '@client/src/hooks/use-browser';
import { cancelPendingGo, clearIntent, intentProps } from '@client/src/lib/navIntent';
import { followPointer, type PointerEndReason, type PointerSession } from '@client/src/lib/pointerSession';
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from '@/components/ui/menu';
import { prefersReducedMotion } from '@/components/ui/motion';
import { Dot } from './ui';
import { scrollBehavior } from './scrollMotion';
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
  computeInlineTabDrag,
  computeTabStripFlip,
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
  type TabSlotBox,
  type WorkTab,
} from './workTabs';
import {
  activeTabOf,
  canMergeGroup,
  canSplitTo,
  closeOtherTabsInGroup,
  closePaneGroup,
  closePaneTab,
  closeTabsToRightInGroup,
  findLeaf,
  focusPaneGroup,
  formatReopenEvictedToast,
  getClosedTabHistory,
  getPaneLayout,
  hasReopenableClosedTab,
  isSplittableRoute,
  leafTargetOf,
  leavesOf,
  matchSplitShortcut,
  mergePaneGroup,
  MIN_SPLIT_VIEWPORT_W,
  moveFocusByDirection,
  moveFocusByDirectionPure,
  movePaneTab,
  openTargetInGroup,
  paneFocusUrl,
  paneTargetId,
  paneTargetPath,
  promoteWorkTab,
  reopenLastClosedTab,
  resolveShortcutActiveTabId,
  splitActiveGroupRight,
  splitTabFromGroup,
  toggleMaximizePaneGroup,
  togglePaneTabPinned,
  useClosedTabHistory,
  usePaneLayout,
  useSplitDrag,
  useSplitViewport,
  useTabCapBlocked,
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
const TAB_FLIP_MS = 200;
const TAB_ENTER_MS = 160;
const TAB_EASE = 'cubic-bezier(0.22, 1, 0.36, 1)';
const TAB_FLIP_ANIM_ID = 'cv-tab-flip';
const TAB_ENTER_ANIM_ID = 'cv-tab-enter';

/** 读取标签元素当前动画叠加的水平位移（px），用于连续快速关签/锁定时无跳变衔接 */
function readCurrentTranslateX(el: HTMLElement): number {
  if (typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') return 0;
  const raw: string = window.getComputedStyle(el).transform;
  if (!raw || raw === 'none') return 0;
  if (typeof DOMMatrixReadOnly !== 'undefined') {
    const tx: number = new DOMMatrixReadOnly(raw).m41;
    return Number.isFinite(tx) ? tx : 0;
  }
  const m2d: RegExpMatchArray | null = /^matrix\(([^)]+)\)$/u.exec(raw);
  if (m2d) {
    const parts: string[] = m2d[1].split(',');
    const tx: number = Number(parts[4]);
    return Number.isFinite(tx) ? tx : 0;
  }
  return 0;
}

/** 采集标签条内所有标签在内容坐标系下的当前视觉左沿（含行内拖拽位移，供拖拽松手与取消衔接） */
function collectStripLefts(strip: HTMLElement): Map<string, number> {
  const out = new Map<string, number>();
  const sr: DOMRect = strip.getBoundingClientRect();
  for (const el of strip.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')) {
    const id: string | undefined = el.dataset.tabId;
    if (!id) continue;
    out.set(id, el.getBoundingClientRect().left - sr.left + strip.scrollLeft);
  }
  return out;
}

/** 采集标签条内所有标签去除水平 transform 后的静置布局内容左沿（不随在途 FLIP 动画偏移） */
function collectRestingStripLefts(strip: HTMLElement): Map<string, number> {
  const out = new Map<string, number>();
  const sr: DOMRect = strip.getBoundingClientRect();
  for (const el of strip.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')) {
    const id: string | undefined = el.dataset.tabId;
    if (!id) continue;
    out.set(id, el.getBoundingClientRect().left - sr.left + strip.scrollLeft - readCurrentTranslateX(el));
  }
  return out;
}

function cancelTabAnims(el: HTMLElement): void {
  if (typeof el.getAnimations !== 'function') return;
  for (const anim of el.getAnimations()) {
    if (anim.id === TAB_FLIP_ANIM_ID || anim.id === TAB_ENTER_ANIM_ID) anim.cancel();
  }
}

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
  const qc = useQueryClient();
  const split: PaneLayoutStateV2 = usePaneLayout();
  const capBlockedSeq: number = useTabCapBlocked();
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

  // 当前窗格 12 张全受保护（锁定 / 看板 / 请你接手网页签）无法再开新签时给轻提示，并把地址栏对齐回当前激活签
  const prevCapBlockedRef = useRef<number>(capBlockedSeq);
  useEffect(() => {
    if (capBlockedSeq === prevCapBlockedRef.current) return;
    prevCapBlockedRef.current = capBlockedSeq;
    toast.info('这一格 12 张都留着，先解锁或关一张再开', { id: 'tab-cap-protected' });
    syncSplitUrl(getPaneLayout(), true);
  }, [capBlockedSeq, syncSplitUrl]);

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
    const guardOptionChar = (target: EventTarget | null, ch: string): void => {
      sigmaGuardCleanupRef.current?.();
      const onBeforeInput = (ev: InputEvent): void => {
        const hitTarget: boolean = !target
          || ev.target === target
          || (target instanceof Node && ev.target instanceof Node && target.contains(ev.target));
        if (ev.data === ch && hitTarget) {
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
            const curLeaf: PaneLeaf | undefined = findLeaf(split.root, split.focusedGroupId);
            if (curLeaf && curLeaf.tabs.length > 0 && curLeaf.tabs.every((t: WorkTab) => Boolean(t.pinned))) {
              toast.info('这一格全锁着，先解锁再关', { id: 'tab-pinned-guard' });
            } else {
              syncSplitUrl(closePaneGroup(split.focusedGroupId), true);
            }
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
      if (act.type === 'reopen-closed') {
        const hasClosed: boolean = hasReopenableClosedTab(split, getClosedTabHistory());
        if (!hasClosed) {
          // 历史为空或全已重新打开时：备用键 ⌥⇧T/Alt+Shift+T 给轻提示；Cmd/Ctrl+Shift+T 放行给浏览器宿主
          if (e.altKey) {
            e.preventDefault();
            if (editing) {
              e.stopPropagation();
              guardOptionChar(e.target ?? document.activeElement, 'ˇ');
            }
            toast.info('没有能找回的标签了', { id: 'tab-reopen-empty' });
          }
          return;
        }
        e.preventDefault();
        if (editing) {
          e.stopPropagation();
          if (e.altKey) guardOptionChar(e.target ?? document.activeElement, 'ˇ');
        }
        cancelPendingGo();
        clearIntent();
        const res = reopenLastClosedTab();
        if (res.reopened) {
          const reopenMsg: string | null = formatReopenEvictedToast(
            res.evicted,
            qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY),
            mac ? '⌥⇧T' : 'Alt+Shift+T',
          );
          if (reopenMsg) toast.info(reopenMsg);
          syncSplitUrl(res.state, false, true);
        }
        return;
      }
      e.preventDefault();
      if (act.type === 'close' && editing) e.stopPropagation();
      cancelPendingGo();
      clearIntent();
      if (act.type === 'switch') {
        const res = openTargetInGroup(workTabToTarget(act.tab), { groupId: keyLeaf?.id, flash: false });
        syncSplitUrl(res.state, false, true);
      } else if (act.type === 'close-locked') {
        if (editing) {
          e.stopPropagation();
          if (e.altKey) guardOptionChar(e.target ?? document.activeElement, '∑');
        }
        toast.info('这张锁着呢，先解锁再关', { id: 'tab-pinned-guard' });
      } else {
        if (editing) {
          if (e.altKey) guardOptionChar(e.target ?? document.activeElement, '∑');
          if (document.activeElement instanceof HTMLElement && isEditableElement(document.activeElement)) {
            document.activeElement.blur();
          }
        }
        syncSplitUrl(closePaneTab(tabId(act.tab), keyLeaf?.id), multiGroup);
      }
    };

    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [loc.pathname, mac, qc, split, multiGroup, viewportWidth, inSplitView, visiblePanes, syncSplitUrl]);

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
  const closedHistory = useClosedTabHistory();
  const canReopenClosed: boolean = useMemo(
    () => hasReopenableClosedTab(split, closedHistory),
    [split, closedHistory],
  );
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
  const [inlineDraggingId, setInlineDraggingId] = useState<string | null>(null);

  // 拖拽真换了位、跨组移动或拖进了分屏：拦下松手后那一下 click（按下手抖几像素但没移动的照常算点击）
  const suppressClickRef = useRef<boolean>(false);
  // pointerdown 已完成切签时记下目标 id，拦下紧随其后的原生 Link click 防止重复入栈
  const pointerActivatedRef = useRef<string | null>(null);
  // 正在进行同窗格横向重排拖拽（期间挂起 FLIP，待落位后再由 FLIP 接手收尾）
  const inlineDraggingRef = useRef<boolean>(false);
  // 上一次稳定布局的标签内容区左沿表、对应横向滚动位置与容器宽（供水平 FLIP 扣滚动换算视觉坐标与防大幅改宽误播）
  const prevLeftsRef = useRef<Map<string, number>>(new Map());
  const prevScrollLeftRef = useRef<number>(0);
  const prevStripWidthRef = useRef<number>(0);
  const justFlippedRef = useRef<boolean>(false);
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
  const activeTabPinned: boolean = Boolean(activeTab?.pinned);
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

  const reopenHint: string = mac ? '⌥⇧T' : 'Alt+Shift+T';
  const reopenTitle: string = mac
    ? '桌面应用里也能按 ⌘⇧T；普通浏览器占了就用 ⌥⇧T'
    : '桌面应用里也能按 Ctrl+Shift+T；普通浏览器占了就用 Alt+Shift+T';

  const reopenClosedSynced = useCallback((): void => {
    const res = reopenLastClosedTab();
    if (res.reopened) {
      const reopenMsg: string | null = formatReopenEvictedToast(res.evicted, snapRef.current, reopenHint);
      if (reopenMsg) toast.info(reopenMsg);
      syncSplitUrl(res.state, false, true);
    }
  }, [reopenHint, syncSplitUrl]);

  const tabLayoutSig: string = useMemo(
    () => leaf.tabs.map((t: WorkTab) => `${tabId(t)}:${t.pinned ? 1 : 0}`).join('|'),
    [leaf.tabs],
  );

  // 标签增删、重排、锁定/解锁归位或跨组落位时执行仅 transform/opacity 的水平 FLIP 平滑补位（扣除滚动变化按视觉坐标计算，遵守减弱动效）
  useLayoutEffect(() => {
    const strip: HTMLDivElement | null = stripRef.current;
    if (!strip) return;
    if (inlineDraggingRef.current) {
      // 同窗格拖拽中途若外部同步改动了标签列，先干净收掉过期拖拽再刷新坐标基线
      dragCancelRef.current?.();
    }
    const stripWidth: number = strip.clientWidth;
    // 仅在窗格拆分/合拢/大幅缩放（>80px）时跳过 FLIP；单枚「向右拆分」按钮显隐（约 28px）保留新签轻入与补位
    const resized: boolean = prevStripWidthRef.current > 0 && Math.abs(stripWidth - prevStripWidthRef.current) > 80;
    const prevScrollLeft: number = prevScrollLeftRef.current;
    const els: HTMLElement[] = [...strip.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')];
    const effectivePrev = new Map<string, number>();
    for (const el of els) {
      const id: string | undefined = el.dataset.tabId;
      if (!id) continue;
      const baseLeft: number | undefined = prevLeftsRef.current.get(id);
      if (baseLeft !== undefined) {
        const runningFlip: boolean = typeof el.getAnimations === 'function'
          && el.getAnimations().some((a: Animation) => a.id === TAB_FLIP_ANIM_ID && a.playState === 'running');
        effectivePrev.set(id, runningFlip ? baseLeft + readCurrentTranslateX(el) : baseLeft);
      }
      cancelTabAnims(el);
    }
    const nextScrollLeft: number = strip.scrollLeft;
    const nextLefts: Map<string, number> = collectStripLefts(strip);
    const shouldAnimate: boolean = !resized && !prefersReducedMotion() && typeof strip.animate === 'function';
    if (shouldAnimate) {
      const plan = computeTabStripFlip(effectivePrev, nextLefts, { prevScrollLeft, nextScrollLeft });
      if (plan.moves.size > 0 || plan.entered.length > 0) {
        const byId = new Map<string, HTMLElement>();
        for (const el of els) {
          if (el.dataset.tabId) byId.set(el.dataset.tabId, el);
        }
        for (const [id, dx] of plan.moves) {
          byId.get(id)?.animate(
            [{ transform: `translate3d(${dx}px, 0, 0)` }, { transform: 'translate3d(0, 0, 0)' }],
            { duration: TAB_FLIP_MS, easing: TAB_EASE, id: TAB_FLIP_ANIM_ID },
          );
        }
        for (const id of plan.entered) {
          byId.get(id)?.animate(
            [{ opacity: 0, transform: 'translate3d(0, 4px, 0)' }, { opacity: 1, transform: 'translate3d(0, 0, 0)' }],
            { duration: TAB_ENTER_MS, easing: TAB_EASE, id: TAB_ENTER_ANIM_ID },
          );
        }
      }
    }
    prevLeftsRef.current = nextLefts;
    prevScrollLeftRef.current = nextScrollLeft;
    prevStripWidthRef.current = stripWidth;
    justFlippedRef.current = true;
  }, [tabLayoutSig]);

  // 标签列表未变但单签宽度变化（如标题补齐、未读加粗、按住 Alt 出现编号角标）时刷新静置布局基线，避免下一次 FLIP 起点偏移
  useLayoutEffect(() => {
    if (justFlippedRef.current) {
      justFlippedRef.current = false;
      return;
    }
    const strip: HTMLDivElement | null = stripRef.current;
    if (!strip || inlineDraggingRef.current || strip.clientWidth <= 0) return;
    prevLeftsRef.current = collectRestingStripLefts(strip);
    prevScrollLeftRef.current = strip.scrollLeft;
    prevStripWidthRef.current = strip.clientWidth;
  });

  // 左右溢出微渐隐状态同步
  const syncFade = useCallback((): void => {
    const el: HTMLDivElement | null = stripRef.current;
    if (!el) return;
    const left: boolean = el.scrollLeft > 2;
    const right: boolean = el.scrollWidth - el.clientWidth - el.scrollLeft > 2;
    setFade((prev) => (prev.left === left && prev.right === right ? prev : { left, right }));
  }, []);

  // 当前激活标签自动横向滚入标签条视野（随 activeTabId 或 activeTabPinned 变化触发：切签与锁定/解锁归位都会滚回可见区，
  // 滚到远处关闭非激活签时不会误拽回当前签；扣除在途 FLIP 位移按静置位置判定，绝不调用外层 scrollIntoView）
  useEffect(() => {
    const strip: HTMLDivElement | null = stripRef.current;
    if (!activeTabId || draggingTabId || inlineDraggingId || !strip) return;
    const el: HTMLElement | null = strip.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(activeTabId)}"]`);
    if (el) {
      const sr: DOMRect = strip.getBoundingClientRect();
      const er: DOMRect = el.getBoundingClientRect();
      const tx: number = readCurrentTranslateX(el);
      const restLeft: number = er.left - tx;
      const restRight: number = er.right - tx;
      const pad = 4;
      let nextLeft: number | null = null;
      if (restLeft < sr.left + pad) {
        nextLeft = Math.max(0, strip.scrollLeft + (restLeft - sr.left) - pad);
      } else if (restRight > sr.right - pad) {
        nextLeft = strip.scrollLeft + (restRight - sr.right) + pad;
      }
      if (nextLeft !== null && Math.abs(nextLeft - strip.scrollLeft) >= 1) {
        if (typeof strip.scrollTo === 'function') {
          strip.scrollTo({ left: nextLeft, behavior: scrollBehavior() });
        } else {
          strip.scrollLeft = nextLeft;
        }
        prevScrollLeftRef.current = strip.scrollLeft;
      }
    }
    syncFade();
  }, [activeTabId, activeTabPinned, draggingTabId, inlineDraggingId, syncFade]);

  // 鼠标滚轮横向滑动标签条 + ResizeObserver 监听条宽与单签宽度变化（刷新溢出渐隐与静置基线）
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
        prevScrollLeftRef.current = el.scrollLeft;
        syncFade();
      }
    };
    const onScroll = (): void => {
      prevScrollLeftRef.current = el.scrollLeft;
      syncFade();
      setCtxMenu(null);
    };
    let roRaf = 0;
    const onResize = (): void => {
      if (!inlineDraggingRef.current && el.clientWidth > 0) {
        prevStripWidthRef.current = el.clientWidth;
        prevLeftsRef.current = collectRestingStripLefts(el);
        prevScrollLeftRef.current = el.scrollLeft;
      }
      if (roRaf) return;
      roRaf = window.requestAnimationFrame(() => {
        roRaf = 0;
        syncFade();
      });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    el.addEventListener('scroll', onScroll, { passive: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(onResize);
    if (ro) {
      ro.observe(el);
      for (const tabEl of el.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')) ro.observe(tabEl);
    }
    syncFade();
    return () => {
      el.removeEventListener('wheel', onWheel);
      el.removeEventListener('scroll', onScroll);
      ro?.disconnect();
      if (roRaf) window.cancelAnimationFrame(roRaf);
    };
  }, [tabLayoutSig, syncFade]);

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
    if (stripRef.current && !inlineDraggingRef.current) {
      prevScrollLeftRef.current = stripRef.current.scrollLeft;
    }
    if (focused || !multiGroup || e.button !== 0) return;
    const el = e.target as Element | null;
    if (!el || !barRef.current?.contains(el)) return;
    if (el.closest('.wt-x, .ptb-act, .sp-btn, .wt-tab')) return;
    syncSplitUrl(focusPaneGroup(leaf.id), true);
  };

  const onBarDoubleClick = (e: React.MouseEvent<HTMLDivElement>): void => {
    if (!multiGroup) return;
    const el = e.target as Element | null;
    if (!el || !barRef.current?.contains(el)) return;
    if (el.closest('.wt-tab, button, a, input')) return;
    e.preventDefault();
    syncSplitUrl(toggleMaximizePaneGroup(leaf.id), true);
  };

  // 统一指针拖拽：左键无修饰键、不在 × 上时按下即切签（避免松手滑到 × 或缝里丢点击）；6px 阈值防误触；
  // 同窗格标签栏内横向拖动时，被拖标签跟手移动、同分区其余标签实时平滑滑移让位，松手由 FLIP 轻柔落位；
  // 拖出本窗格标签栏即无缝切换为跨窗格拖放停靠（2px 插入线 + 四周 28% 边缘劈分，单签拖自己边缘不亮假蓝框）。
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
    const grabOffset: number = startX - e.currentTarget.getBoundingClientRect().left;
    const pointerType: string = e.pointerType;
    let inlineDrag: {
      slots: TabSlotBox[];
      fromIdx: number;
      targetIdx: number;
      dragDx: number;
      elById: Map<string, HTMLElement>;
    } | null = null;
    let dockSession: ReturnType<typeof startSplitPointerDrag> | null = null;
    let session: PointerSession | null = null;

    const exitInlineDrag = (animateBack: boolean): void => {
      const active = inlineDrag;
      if (!active) return;
      inlineDrag = null;
      const strip: HTMLDivElement | null = stripRef.current;
      const liveLefts: Map<string, number> | null = animateBack && strip && !prefersReducedMotion()
        ? collectStripLefts(strip)
        : null;
      // 先同步摘掉 is-inline-dragging 关停 CSS transform 过渡，再清空行内偏移，确保 restingLefts 读到真实静置位
      barRef.current?.classList.remove('is-inline-dragging');
      for (const el of active.elById.values()) el.style.transform = '';
      inlineDraggingRef.current = false;
      setInlineDraggingId(null);
      if (liveLefts && strip) {
        const restingLefts: Map<string, number> = collectStripLefts(strip);
        for (const [tid, el] of active.elById) {
          const liveX: number | undefined = liveLefts.get(tid);
          const restX: number | undefined = restingLefts.get(tid);
          if (liveX === undefined || restX === undefined) continue;
          const dx: number = Math.round((liveX - restX) * 100) / 100;
          if (Math.abs(dx) >= 1 && typeof el.animate === 'function') {
            cancelTabAnims(el);
            el.animate(
              [{ transform: `translate3d(${dx}px, 0, 0)` }, { transform: 'translate3d(0, 0, 0)' }],
              { duration: TAB_ENTER_MS, easing: TAB_EASE, id: TAB_FLIP_ANIM_ID },
            );
          }
        }
        prevLeftsRef.current = restingLefts;
        prevScrollLeftRef.current = strip.scrollLeft;
      }
    };

    const beginInlineDrag = (): boolean => {
      if (inlineDrag) return true;
      const strip: HTMLDivElement | null = stripRef.current;
      if (!strip) return false;
      const els: HTMLElement[] = [...strip.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')];
      for (const el of els) cancelTabAnims(el);
      const sr: DOMRect = strip.getBoundingClientRect();
      const slots: TabSlotBox[] = [];
      const elById = new Map<string, HTMLElement>();
      for (const el of els) {
        const tid: string | undefined = el.dataset.tabId;
        if (!tid) continue;
        const r: DOMRect = el.getBoundingClientRect();
        slots.push({
          id: tid,
          left: r.left - sr.left + strip.scrollLeft,
          width: r.width,
          pinned: el.dataset.pinned === '1',
        });
        elById.set(tid, el);
      }
      const fromIdx: number = slots.findIndex((s: TabSlotBox) => s.id === id);
      if (fromIdx < 0 || !computeInlineTabDrag(slots, id, slots[fromIdx].left, fromIdx)) return false;
      inlineDrag = { slots, fromIdx, targetIdx: fromIdx, dragDx: 0, elById };
      inlineDraggingRef.current = true;
      setInlineDraggingId(id);
      if (pointerType !== 'touch') session?.capture(barRef.current);
      return true;
    };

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
      if (!inlineDrag && !dockSession) {
        if (Math.hypot(ev.clientX - startX, ev.clientY - startY) < DRAG_THRESHOLD) return;
        cancelPendingGo();
        clearIntent();
        setCtxMenu(null);
      }
      const barRect: DOMRect = bar.getBoundingClientRect();
      const padY: number = inlineDrag ? 10 : 8;
      // 左右边界不加外扩缓冲：分屏下相邻窗格标签栏紧贴零缝隙，拖越本栏左右沿须立即交接给跨窗格停靠
      const outsideBar: boolean = ev.clientY > barRect.bottom + padY
        || ev.clientY < barRect.top - padY
        || ev.clientX < barRect.left
        || ev.clientX > barRect.right;
      if (outsideBar && !dockSession) {
        if (inlineDrag) exitInlineDrag(true);
        beginDock();
      }
      if (dockSession) {
        // 跨窗格停靠拖经本标签栏左右边缘时轻推横滚
        const strip: HTMLDivElement | null = stripRef.current;
        if (strip) {
          const sr: DOMRect = strip.getBoundingClientRect();
          if (ev.clientY >= sr.top - 4 && ev.clientY <= sr.bottom + 6) {
            if (ev.clientX < sr.left + 24 && strip.scrollLeft > 0) {
              strip.scrollLeft -= 10;
              prevScrollLeftRef.current = strip.scrollLeft;
              syncFade();
            } else if (ev.clientX > sr.right - 24 && strip.scrollLeft < strip.scrollWidth - strip.clientWidth) {
              strip.scrollLeft += 10;
              prevScrollLeftRef.current = strip.scrollLeft;
              syncFade();
            }
          }
        }
        dockSession.move(ev.clientX, ev.clientY);
        return;
      }

      if (!inlineDrag && !beginInlineDrag()) return;
      const active = inlineDrag;
      const strip: HTMLDivElement | null = stripRef.current;
      if (!active || !strip) return;
      const sr: DOMRect = strip.getBoundingClientRect();
      if (ev.clientX < sr.left + 24 && strip.scrollLeft > 0) {
        strip.scrollLeft = Math.max(0, strip.scrollLeft - 10);
        prevScrollLeftRef.current = strip.scrollLeft;
        syncFade();
      } else if (ev.clientX > sr.right - 24 && strip.scrollLeft < strip.scrollWidth - strip.clientWidth) {
        strip.scrollLeft = Math.min(strip.scrollWidth - strip.clientWidth, strip.scrollLeft + 10);
        prevScrollLeftRef.current = strip.scrollLeft;
        syncFade();
      }
      const desiredLeft: number = (ev.clientX - grabOffset) - sr.left + strip.scrollLeft;
      const plan = computeInlineTabDrag(active.slots, id, desiredLeft, active.targetIdx);
      if (!plan) return;
      active.dragDx = plan.dragDx;
      const dragEl: HTMLElement | undefined = active.elById.get(id);
      if (dragEl) dragEl.style.transform = `translate3d(${plan.dragDx}px, 0, 0)`;
      if (plan.targetIdx !== active.targetIdx) {
        active.targetIdx = plan.targetIdx;
        if (plan.targetIdx !== active.fromIdx) suppressClickRef.current = true;
        for (const [tid, el] of active.elById) {
          if (tid === id) continue;
          const shift: number = plan.shifts.get(tid) ?? 0;
          el.style.transform = shift ? `translate3d(${shift}px, 0, 0)` : '';
        }
      }
    };

    const finish = (reason: PointerEndReason): void => {
      dragCancelRef.current = null;
      if (dockSession) {
        dockSession.finish(reason !== 'up');
        dockSession = null;
      } else if (inlineDrag) {
        const active = inlineDrag;
        const shouldCommit: boolean = reason === 'up' && active.targetIdx !== active.fromIdx;
        if (shouldCommit) {
          inlineDrag = null;
          const strip: HTMLDivElement | null = stripRef.current;
          if (strip) {
            prevLeftsRef.current = collectStripLefts(strip);
            prevScrollLeftRef.current = strip.scrollLeft;
          }
          barRef.current?.classList.remove('is-inline-dragging');
          for (const el of active.elById.values()) el.style.transform = '';
          inlineDraggingRef.current = false;
          setInlineDraggingId(null);
          movePaneTab(id, leaf.id, active.targetIdx);
        } else {
          exitInlineDrag(reason === 'up' || Math.abs(active.dragDx) >= 1);
        }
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
  const isSoleSingleBoard = (tb: WorkTab): boolean => tb.type === 'board' && leaf.tabs.length === 1 && !multiGroup;
  const canCloseTab = (tb: WorkTab | null): boolean => Boolean(tb && !tb.pinned && !isSoleSingleBoard(tb));
  const canCloseOthersOf = (keepId: string): boolean => Boolean(keepId && leaf.tabs.some((t: WorkTab) => tabId(t) !== keepId && !t.pinned));
  const canCloseRightOf = (idx: number): boolean => idx >= 0 && leaf.tabs.slice(idx + 1).some((t: WorkTab) => !t.pinned);
  const canCloseAllTabs: boolean = leaf.tabs.some((t: WorkTab) => !t.pinned && !isSoleSingleBoard(t));
  const canCloseGroupAction: boolean = multiGroup
    ? leaf.tabs.some((t: WorkTab) => !t.pinned)
    : canCloseAllTabs;
  const showAltBadges: boolean = altHeld && focused;
  const tabInsert = dragSession?.tabInsert?.groupId === leaf.id ? dragSession.tabInsert : null;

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
    if (tb.type === 'board') {
      return {
        label: '看板',
        lead: <LayoutDashboard className="wt-ic" aria-hidden="true" />,
        code: null,
        extra: null,
        unread: false,
      };
    }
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
      className={`ptb${focused ? ' is-focused' : ''}${multiGroup ? ' is-multi' : ''}${draggingTabId || inlineDraggingId ? ' is-dragging' : ''}${inlineDraggingId ? ' is-inline-dragging' : ''}${showAltBadges ? ' alt-held' : ''}`}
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
          {leaf.tabs.map((tb: WorkTab, idx: number) => {
            const id: string = tabId(tb);
            const target: PaneTarget = workTabToTarget(tb);
            const to: string = paneTargetPath(target);
            const isOn: boolean = id === activeTabId;
            const isPreview: boolean = Boolean(tb.preview);
            const isPinned: boolean = Boolean(tb.pinned);
            const isFixedShort: boolean = tb.type === 'board' || tb.type === 'butler' || tb.type === 'activity';
            const isPinBoundary: boolean = isPinned && idx < leaf.tabs.length - 1 && !leaf.tabs[idx + 1]?.pinned;
            const canCloseThis: boolean = canCloseTab(tb);
            const isDragging: boolean = draggingTabId === id || inlineDraggingId === id;
            const shortcut: string = focused ? tabShortcutHint(idx, leaf.tabs.length, mac) : '';
            const previewNote: string = isPreview ? ' · 预览中 · 双击保持打开' : '';
            const pinNote: string = isPinned ? ' · 已锁定' : '';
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
                data-pinned={isPinned ? '1' : undefined}
                role="tab"
                aria-selected={isOn}
                className={`wt-tab${tb.type === 'board' ? ' wt-tab-board' : ''}${isFixedShort ? ' wt-tab-fixed' : ''}${isOn ? ' on' : ''}${isPreview ? ' is-preview' : ''}${isPinned ? ' is-pinned' : ''}${isPinBoundary ? ' pin-boundary' : ''}${isDragging ? ' dragging' : ''}${vis.unread ? ' unseen' : ''}${badge ? ' has-hint' : ''}${insertCls}${vis.extraCls ?? ''}`}
                style={vis.tabStyle}
                onPointerDown={(e: React.PointerEvent<HTMLDivElement>) => onTabPointerDown(tb, vis.label, e)}
                onContextMenu={(e: React.MouseEvent) => onTabContextMenu(tb, e)}
                onAuxClick={(e: React.MouseEvent) => {
                  if (e.button !== 1) return;
                  if (isPinned) {
                    e.preventDefault();
                    e.stopPropagation();
                    toast.info('这张锁着呢，先解锁再关', { id: 'tab-pinned-guard' });
                    return;
                  }
                  if (canCloseThis) onCloseBtn(id, e);
                }}
              >
                <Link
                  to={to}
                  className="wt-link"
                  title={`${vis.label}${shortcut}${pinNote}${previewNote}`}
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
                {isPinned ? (
                  <span
                    className="wt-lock"
                    data-testid="wt-tab-lock-badge"
                    role="img"
                    aria-label={`已锁定 ${vis.label}`}
                    title="锁着呢（右键可解锁）"
                  >
                    <Lock className="wt-lock-ic" aria-hidden="true" />
                  </span>
                ) : canCloseThis ? (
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
                ) : null}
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
              canReopenClosed,
              reopenTitle,
              onReopenClosed: reopenClosedSynced,
              canCloseOthers: Boolean(activeTab && canCloseOthersOf(tabId(activeTab))),
              onCloseOthers: () => { if (activeTab) syncSplitUrl(closeOtherTabsInGroup(leaf.id, tabId(activeTab)), true); },
              canCloseGroup: canCloseGroupAction,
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
              {activeTab ? (
                <>
                  <MenuItem
                    data-testid="work-tab-menu-pin"
                    onClick={() => { togglePaneTabPinned(activeTab); }}
                  >
                    {activeTab.pinned ? <LockOpen aria-hidden="true" /> : <Lock aria-hidden="true" />}
                    <span>{activeTab.pinned ? '解锁标签' : '锁定标签'}</span>
                  </MenuItem>
                  <MenuSeparator />
                </>
              ) : null}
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
                data-testid="work-tab-menu-reopen"
                disabled={!canReopenClosed}
                hint={reopenHint}
                title={reopenTitle}
                onClick={reopenClosedSynced}
              >
                <RotateCcw aria-hidden="true" />
                <span>撤销关闭</span>
              </MenuItem>
              <MenuItem
                disabled={!activeTab || !canCloseOthersOf(tabId(activeTab))}
                onClick={() => { if (activeTab) syncSplitUrl(closeOtherTabsInGroup(leaf.id, tabId(activeTab))); }}
              >
                <span>关闭其他标签</span>
              </MenuItem>
              <MenuItem
                disabled={!canCloseRightOf(activeIdx)}
                onClick={() => { if (activeTab) syncSplitUrl(closeTabsToRightInGroup(leaf.id, tabId(activeTab))); }}
              >
                <span>关闭右侧标签</span>
              </MenuItem>
              <MenuItem
                tone="danger"
                disabled={!canCloseAllTabs}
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
          {ctxTab ? (
            <MenuItem
              data-testid="pane-tab-ctx-pin"
              onClick={() => {
                togglePaneTabPinned(ctxTab);
                setCtxMenu(null);
              }}
            >
              {ctxTab.pinned ? <LockOpen aria-hidden="true" /> : <Lock aria-hidden="true" />}
              <span>{ctxTab.pinned ? '解锁标签' : '锁定标签'}</span>
            </MenuItem>
          ) : null}
          {ctxTab?.preview ? (
            <MenuItem
              hint="双击"
              onClick={() => {
                promoteWorkTab(ctxTab);
                setCtxMenu(null);
              }}
            >
              <BookmarkCheck aria-hidden="true" />
              <span>保持打开</span>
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
            data-testid="pane-tab-ctx-reopen"
            disabled={!canReopenClosed}
            hint={reopenHint}
            title={reopenTitle}
            onClick={() => {
              reopenClosedSynced();
              setCtxMenu(null);
            }}
          >
            <RotateCcw aria-hidden="true" />
            <span>撤销关闭</span>
          </MenuItem>
          <MenuItem
            disabled={!canCloseTab(ctxTab)}
            hint={mac ? '⌥W' : 'Alt+W'}
            onClick={() => {
              if (ctxTabId && canCloseTab(ctxTab)) closeTabSynced(ctxTabId);
              setCtxMenu(null);
            }}
          >
            <X aria-hidden="true" />
            <span>关闭标签</span>
          </MenuItem>
          <MenuItem
            disabled={!ctxTab || !canCloseOthersOf(ctxTabId)}
            onClick={() => {
              if (ctxTabId) syncSplitUrl(closeOtherTabsInGroup(leaf.id, ctxTabId), multiGroup);
              setCtxMenu(null);
            }}
          >
            <span>关闭其他标签</span>
          </MenuItem>
          <MenuItem
            disabled={!canCloseRightOf(ctxTabIdx)}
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
            disabled={!canCloseGroupAction}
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
