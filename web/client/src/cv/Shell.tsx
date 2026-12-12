/// <reference types="vite/client" />
// 样式的层序和设计令牌最先引入（手机端重构第 1 批，docs/ui.md 样式分层与设计令牌）：先定死各层先后，后面的样式表再往层里放
import './layers.css';
import './tokens.css';
// 手机布局原语与暖石两标签外壳样式：均带 @layer 声明，引入先后不影响层序
import './m/primitives.css';
import './m/shell.css';
import React, { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigate, useNavigationType, useMatch, type Location, type NavigateOptions, type To } from 'react-router-dom';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Toaster } from '@/components/ui/sonner';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { useSnapshotCache } from '@client/src/hooks/use-snapshot-cache';
import { abortPrefetch, setPollPages, setPollPath, topicOfPath, useSettings, useSnapshot, useSnapshotTier, useWarmup, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { readCachedPluginsIndex, usePluginsIndex } from '@client/src/hooks/use-plugins';
import { useBrowser, useBrowserTopicKeysSig } from '@client/src/hooks/use-browser';
import { cancelPendingGo, clearIntent, setNavigator, settleIntent, useNavIntentStore, type NavIntent, type NavOpts } from '@client/src/lib/navIntent';
import { KeepAlivePool, type KeepDynamicSpec, type KeepSpec, type KeepStageProps, type VisiblePaneSlot } from '@client/src/lib/keepAlive';
import Board from './Board';
import { ActivityPage, BrowserTabPage, ButlerPage, DocTabPage, MobileLobbyPage, NewTopicPage, preloadPages, preloadRoute, ProjectPage, TopicPage, WorkbenchAppPage } from './pages';
import { loadErrorText } from './format';
import { OfflineBar } from './OfflineBar';
import { applyChrome, getUi, useCollapsed } from './store';
import { bootQuietLeft, endBootQuiet } from '@client/src/lib/bootQuiet';
import { flushRoomReadKeepalive, putRoomRead } from '@client/src/api/workbench';
import * as U from './unread';

// 尽早注册跨端已读水位上报传输层，避免手机端冷启停在 /lobby 等非对话页时「全部标已读」拿不到传输实现
U.registerRoomReadTransport({ send: putRoomRead, sendKeepalive: flushRoomReadKeepalive });

import { hidePhoneTabs, isKeyboardOpen, useKeyboardFit, useNoZoom, usePageMotion } from './pageMotion';
import { showSavedPanes } from './panes';
import { useStaleReload } from './staleReload';
import { warmupDelay } from '../data/warmup';
// 方案 A v2 分层样式表：全部带 @layer 声明，取代 7 代旧样式与 .cv.cv 覆盖
import './base-shell.css';
import './tags.css';
import './desktop-v4.css';
import './board-v4.css';
import './chat-v4.css';
import './m/mobile-v4.css';
import './secondary-compat.css';
import './upgrade.css';
import './quota.css';
import './split-pane.css';
import './browser-tab.css';
import './imChat.css';
import './room-split.css';
import { pluginsSupported } from './plugins';
import { collectWorkbenchApps } from './workbenchApps';
import { SideArea } from './Sidebar';
import { TabBar } from './TabBar';
import { useBadgeInset, useBadgeOn } from './platformBadge';
import { PaneShortcuts, PaneTabBar } from './PaneTabBar';
import { fetchWanted, getFetchingTopicKeys, getPreservedUnsyncedTopicKeys } from './ArchiveFetch';
import { collectPreservedTopicKeys, formatUnsyncedTabTitle, parseTopicHintFromDataset, readTopicHint, rememberTopicHint } from './archiveFetchState';
import { keyDir } from './scrollFollow';
import { createPreviewScrollTracker, isEditableElement, isSettingsPath, makeWorkTab, parseWorkRoute, readSavedWorkPath, resolvePhoneBootRoute, tabId, type WorkTab } from './workTabs';
import { diffNewBackgroundSessions, hasBrowserTabQuery, stripBrowserTabQuery } from './browserModel';
import {
  collectFetchingTopicKeys,
  cornerOfGroup,
  dragHoverAt,
  dropOnPaneGroup,
  dropOnTabBar,
  focusedLeafOf,
  focusedPaneOf,
  focusPaneGroup,
  getPaneLayout,
  getPendingHtmlDrag,
  getWorkTabs,
  isSplittableRoute,
  isWorkTabPreview,
  MIN_SPLIT_VIEWPORT_W,
  openBackgroundBrowserPreview,
  openBrowserTabBeside,
  openTargetBeside,
  openTargetInGroup,
  openWorkTabPermanent,
  paneGeometry,
  paneSlotKey,
  paneTargetHash,
  paneTargetId,
  paneTargetPath,
  paneTargetPathname,
  paneViewOf,
  parsePaneTarget,
  parseTargetObj,
  promoteActivePreview,
  prunePaneTabs,
  resolvePaneLocation,
  setPendingHtmlDrag,
  setSplitDrag,
  setSplitViewport,
  splitRatioVar,
  syncRouteToPanes,
  targetToWorkTab,
  useClosedWorkTabs,
  usePaneLayout,
  useSplitViewport,
  useWorkTabs,
  visibleGroupsOf,
  visiblePanesOf,
  type PaneBoxCss,
  type PaneLayoutStateV2,
  type PaneLeaf,
  type PaneSlot,
  type PaneTarget,
} from './splitLayout';
import { notifyEvictedTabs, SplitDragGhost, SplitDropOverlay, SplitSashes } from './SplitChrome';
import { GlobalNoteRail } from './GlobalNoteRail';
// 插件中心、详情页和登录弹窗的样式（原来跟着只读收件箱抽屉一起进来，抽屉下线后在这里引入，载入顺序不变）
import './plugins.css';
import { usePhoneActionTarget } from './actions';
import { whenIdle } from '@client/src/lib/idle';

const LazyProjectAvatarPicker = React.lazy(() => import('./ProjectAvatarPicker').then((m) => ({ default: m.ProjectAvatarPicker })));
const LazyAvatarLightbox = React.lazy(() => import('./AvatarLightbox').then((m) => ({ default: m.AvatarLightbox })));
const LazyQuickSwitch = React.lazy(() => import('./QuickSwitch.tsx').then((m) => ({ default: m.QuickSwitch })));

const ProjectAvatarPicker: React.FC = () => (
  <Suspense fallback={null}>
    <LazyProjectAvatarPicker />
  </Suspense>
);

const AvatarLightbox: React.FC = () => (
  <Suspense fallback={null}>
    <LazyAvatarLightbox />
  </Suspense>
);

const QuickSwitch: React.FC = () => (
  <Suspense fallback={null}>
    <LazyQuickSwitch />
  </Suspense>
);

const dynamicSlotOf = (pathname: string): string | null => {
  const parsed: WorkTab | null = parseWorkRoute(pathname);
  return parsed && parsed.type !== 'board' && parsed.type !== 'butler' && parsed.type !== 'activity' ? tabId(parsed) : null;
};

const renderDynamicSlot = (slotKey: string): React.ReactNode => {
  if (slotKey.startsWith('project:')) return <ProjectPage />;
  if (slotKey.startsWith('app:')) return <WorkbenchAppPage />;
  if (slotKey.startsWith('doc:')) return <DocTabPage />;
  if (slotKey === 'new:new') return <NewTopicPage />;
  if (slotKey.startsWith('browser:')) return <BrowserTabPage />;
  return <TopicPage />;
};

const loadPhoneAction = () => import('./m/PhoneActionSheet').then((m) => ({ default: m.PhoneActionSheet }));
const LazyPhoneActionSheet = React.lazy(loadPhoneAction);

const PhoneActionSheet: React.FC = () => {
  const target = usePhoneActionTarget();
  const [mounted, setMounted] = useState<boolean>(false);
  useEffect(() => {
    if (target && !mounted) setMounted(true);
  }, [target, mounted]);
  if (!mounted && !target) return null;
  return (
    <Suspense fallback={null}>
      <LazyPhoneActionSheet />
    </Suspense>
  );
};

/** 手机冷启动首开落页与上次路由恢复：同一次 SPA 会话只触发一次，点面板回看板不再跳转 */
let phoneBootDone = false;

// 两侧栏拖过的宽度（T741）：模块载入时就放上，首屏按记下的宽度画
try {
  showSavedPanes();
} catch {
  /* 没有 DOM */
}

/** 浏览器顶栏、状态栏和页面外沿跟着主题（T1002）：挂上时照当前主题设一次；之后换主题由 store.ts 的 setLight 在两帧后设（不挤在点击那一帧） */
function useChromeColor(): void {
  useEffect(() => applyChrome(getUi().light), []);
}

/** 返回时回到原来的位置：按窗格与历史条目分别记下主栏滚动区滚到哪，后退/前进时只在对应窗格内还原，避免多窗格互相覆写。
 *  对话区（.feed）自己按话题记（Conversation 的 getScroll），这里不管 */
function useScrollMemory(focusedPaneId: string): void {
  const loc = useLocation();
  const how = useNavigationType();
  const at = useRef<string>(loc.key);
  const focusRef = useRef<string>(focusedPaneId);
  focusRef.current = focusedPaneId;
  const mem = useRef<Map<string, { cls: string; top: number }>>(new Map());
  useEffect(() => {
    const metaCache = new WeakMap<HTMLElement, { skip: boolean; pid: string }>();
    const on = (e: Event): void => {
      const t: EventTarget | null = e.target;
      if (!(t instanceof HTMLElement) || !t.className || typeof t.className !== 'string') return;
      let meta = metaCache.get(t);
      if (!meta) {
        const skip: boolean = !t.closest('.cv .main') || Boolean(t.closest('.feed'));
        const pid: string = skip ? 'main' : (t.closest<HTMLElement>('[data-pane-id]')?.dataset.paneId ?? 'main');
        meta = { skip, pid };
        metaCache.set(t, meta);
      }
      if (meta.skip) return;
      mem.current.set(`${meta.pid}:${at.current}`, { cls: t.className, top: t.scrollTop });
    };
    document.addEventListener('scroll', on, { capture: true, passive: true });
    return () => document.removeEventListener('scroll', on, true);
  }, []);
  useLayoutEffect(() => {
    at.current = loc.key;
    const pid: string = focusRef.current || 'main';
    const want = how === 'POP' ? (mem.current.get(`${pid}:${loc.key}`) ?? mem.current.get(`main:${loc.key}`)) : undefined;
    if (!want) return undefined;
    const escapedCls: string = want.cls.trim().split(/\s+/u).map((c: string) => CSS.escape(c)).join('.');
    const scopedSel: string = `.cv .main [data-pane-id="${CSS.escape(pid)}"] .${escapedCls}`;
    const fallbackSel: string = `.cv .main .${escapedCls}`;
    let tries = 0;
    let id = 0;
    // 列表可能下一帧才画全：最多等 30 帧，够高了就放回去
    const put = (): void => {
      const scoped: HTMLElement | null = [...document.querySelectorAll<HTMLElement>(scopedSel)].find((x: HTMLElement) => x.getClientRects().length > 0) ?? null;
      const el: HTMLElement | null = scoped ?? ([...document.querySelectorAll<HTMLElement>(fallbackSel)].find((x: HTMLElement) => x.getClientRects().length > 0) ?? null);
      if (el && (el.scrollHeight - el.clientHeight >= want.top || tries >= 30)) {
        el.scrollTop = want.top;
        return;
      }
      tries += 1;
      if (tries <= 30) id = window.requestAnimationFrame(put);
    };
    put();
    return () => window.cancelAnimationFrame(id);
  }, [loc.key, how]);
}

/** 从站内 <a> 链接提取路由 pathname、search 与 hash，兼容根路径和托管子路径前缀 */
function appPathFromAnchor(a: HTMLAnchorElement): { pathname: string; search: string; hash: string } | null {
  try {
    const u = new URL(a.href, window.location.href);
    if (u.origin !== window.location.origin) return null;
    const m = /(\/(?:topics\/[^/]+|projects\/[^/]+(?:\/.*)?|apps\/[^/]+\/[^/]+(?:\/.*)?|docs\/(?:note\/(?:topic|project)\/[^/]+|artifact\/[^/]+\/[^/]+\/[^/]+)|browser\/[^/]+|butler|activity|new))$/u.exec(u.pathname);
    if (m) return { pathname: m[1], search: u.search, hash: u.hash };
    const raw: string = a.getAttribute('href') ?? '';
    if (raw === '/' || raw === './' || u.pathname === '/') return { pathname: '/', search: u.search, hash: u.hash };
    const basePrefix: string = (window.location.pathname.split(/\/(?:topics|projects|apps|docs|browser|butler|activity|settings|search|memory|schedules|usage|new)\b/u)[0] || '').replace(/\/+$/u, '');
    if (basePrefix && u.pathname.replace(/\/+$/u, '') === basePrefix) return { pathname: '/', search: u.search, hash: u.hash };
    return { pathname: u.pathname, search: u.search, hash: u.hash };
  } catch {
    return null;
  }
}

/** 点了导航、新页面还没出来时主栏顶上那条细进度条（lib/navIntent.ts）：按下就挂上，CSS 里延迟 120 毫秒才显出来（快的导航不闪）；
 *  动画只动 transform，主线程忙着画新页面时由合成线程接着动 */
const NavProgress: React.FC = () => {
  // 点了以后 150 毫秒还没到才挂（navIntent.ts SLOW_MS）：快的切页不插拔这个节点（T1081 三期）
  const on: boolean = useNavIntentStore((st: NavIntent) => st.slow && st.to !== null);
  return on ? <div className="nav-prog" role="progressbar" aria-label="正在打开" /> : null;
};

/** 保活池（lib/keepAlive.tsx）：常来回切的一级页切走只藏起来，切回来瞬切；藏着的页不重画、不轮询、不跑计时。
 *  电脑留看板、大厅两页，手机再加话题列表（底栏常点；专项一览很轻，不占着）。
 *  T1081 三期试过再留最近一个话题页（只一个槽）：手机“再次去回答”就绪反而从约 200 慢到约 300 毫秒（露出藏着的整页要重算 1700 多个节点的样式，
 *  比第 0 帧只画问题卡还慢），还多占约 1000 个 DOM 节点，没留。话题页从路径取 key（topicSlot.ts），以后要再试只需把槽加回这里 */
const KEEP_DESKTOP: readonly KeepSpec[] = [
  { path: '/', match: (p: string) => p === '/', render: () => <Board /> },
  { path: '/butler', match: (p: string) => p === '/butler', render: () => <ButlerPage /> },
  { path: '/activity', match: (p: string) => p === '/activity', render: () => <ActivityPage /> },
];
/** 临时最大化时那一格铺满舞台 */
const FULL_BOX: PaneBoxCss = { left: '0%', top: '0%', width: '100%', height: '100%' };

const KEEP_PHONE: readonly KeepSpec[] = [
  { path: '/lobby', match: (p: string) => p === '/lobby', render: () => <MobileLobbyPage /> },
  { path: '/', match: (p: string) => p === '/', render: () => <Board /> },
];

/** 零 DOM 网页签后台同步器：独立承载 /api/browser 轮询、按当前可见页绑定的后台新会话预览签与 ?tab=browser 直达，避免缩略帧每 2 秒触发整个 Shell 重画 */
const BrowserShellSync: React.FC<{
  desktop: boolean;
  viewportWidth: number;
  snapRef: { readonly current: { readonly projects?: readonly { readonly key: string; readonly lead_topic_key?: string | null }[] } | undefined };
}> = React.memo(function BrowserShellSync({
  desktop,
  viewportWidth,
  snapRef,
}) {
  const loc = useLocation();
  const navigate = useNavigate();
  const browserQuery = useBrowser();
  const browserSessions = browserQuery.data?.data?.sessions;
  const knownBrowserKeysRef = useRef<Set<string> | null>(null);

  useEffect(() => {
    if (!browserSessions) return;
    if (knownBrowserKeysRef.current === null) {
      knownBrowserKeysRef.current = new Set(browserSessions.map((s) => s.topic_key).filter(Boolean));
      return;
    }
    const fresh = diffNewBackgroundSessions(knownBrowserKeysRef.current, browserSessions);
    for (const s of browserSessions) {
      if (s.topic_key) knownBrowserKeysRef.current.add(s.topic_key);
    }
    if (!desktop || !fresh.length) return;
    const projects = snapRef.current?.projects;
    for (const s of fresh) {
      openBackgroundBrowserPreview(
        makeWorkTab('browser', s.topic_key, {
          preview: true,
          title: s.title || undefined,
          browser: {
            url: s.url,
            controlMode: s.control === 'agent' ? 'cua' : 'human',
            boundTopicKey: s.topic_key,
            control: s.control,
          },
        }),
        { viewportWidth, pathname: loc.pathname, projects },
      );
    }
  }, [desktop, browserSessions, viewportWidth, loc.pathname, snapRef]);

  useEffect(() => {
    if (!hasBrowserTabQuery(loc.search)) return;
    const topicMatch: RegExpMatchArray | null = /^\/topics\/([^/]+)$/u.exec(loc.pathname);
    if (!topicMatch) return;
    let topicKey = '';
    try {
      topicKey = decodeURIComponent(topicMatch[1]);
    } catch {
      return;
    }
    if (!topicKey) return;
    const cleanedSearch: string = stripBrowserTabQuery(loc.search);
    if (!desktop) {
      void navigate(`/browser/${encodeURIComponent(topicKey)}`, { replace: true });
      return;
    }
    openTargetInGroup({ kind: 'topic', key: topicKey, ...(cleanedSearch ? { search: cleanedSearch } : {}), ...(loc.hash ? { hash: loc.hash } : {}) });
    const matchedSession = browserSessions?.find((s) => s.topic_key === topicKey);
    const next: PaneLayoutStateV2 = openBrowserTabBeside(
      makeWorkTab('browser', topicKey, {
        title: matchedSession?.title || undefined,
        browser: {
          url: matchedSession?.url ?? '',
          controlMode: matchedSession?.control === 'agent' ? 'cua' : 'human',
          boundTopicKey: topicKey,
          ...(matchedSession ? { control: matchedSession.control } : {}),
        },
      }),
      viewportWidth,
    );
    const focusedUrl: string = paneTargetPath(focusedPaneOf(next).target);
    void navigate(focusedUrl, { replace: true });
  }, [desktop, loc.pathname, loc.search, loc.hash, browserSessions, viewportWidth, navigate]);

  return null;
});

const Shell: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const wide: boolean = useIsWide();
  const loc = useLocation();
  const how = useNavigationType();
  const isDirectApp: boolean = loc.pathname.startsWith('/apps/');
  // 首屏骨架的侧栏和成品一样宽：收起的、768–1023 的窄电脑外壳是图标宽，不先画 256px 再缩回去（整个主栏左右挪一下）
  const sideMini: boolean = useCollapsed() || !wide;
  const { isLoading, isError, error, refetch, data } = useSnapshot({ defer: isDirectApp });
  const snapDataRef = useRef(data);
  snapDataRef.current = data;
  const ops = useSettings().data?.data?.ops;
  const pluginsReady: boolean = ops !== undefined ? pluginsSupported(ops) : (isDirectApp || Boolean(readCachedPluginsIndex()));
  const pluginsIdx = usePluginsIndex(pluginsReady, false);
  const browserKeysSig: string | null = useBrowserTopicKeysSig();
  const browserTopicKeys: ReadonlySet<string> | undefined = useMemo(() => {
    if (browserKeysSig === null) return undefined;
    return new Set<string>(browserKeysSig ? browserKeysSig.split('\u001e') : []);
  }, [browserKeysSig]);
  const appKeys: ReadonlySet<string> | undefined = useMemo(() => {
    const idxData = pluginsIdx.data?.data;
    if (!idxData) return undefined;
    return new Set<string>(collectWorkbenchApps(idxData, { includeInboxSource: true }).map((a) => a.key));
  }, [pluginsIdx.data?.data]);
  useSnapshotCache();
  // 发版之前打开、没刷新的旧页面：切走时自动刷新（旧页面按旧规则算话交给谁，修过的串台会再出现）
  useStaleReload();
  // 两阶段导航（lib/navIntent.ts）：链接、看板按钮点了先画高亮，下一帧再用这个 navigate 切页
  const navigate = useNavigate();
  const paneState: PaneLayoutStateV2 = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const stageRef = useRef<HTMLDivElement | null>(null);
  const paneLocCache = useRef<Map<string, Location>>(new Map());
  useEffect(() => {
    setNavigator((to: string, o?: NavOpts) => navigate(to, o));
    return () => setNavigator(null);
  }, [navigate]);
  // 冷启深链与导航瞬间即刻并行预加载目标路由分包，不再干等首屏快照落地
  useEffect(() => {
    preloadRoute(loc.pathname);
  }, [loc.pathname]);
  // 外部路由、深链或浏览器前进后退在 layout 阶段一次同步进聚焦分组（标签与窗格同一份状态，不再两边各同步一遍）
  useLayoutEffect(() => {
    if (!desktop || isSettingsPath(loc.pathname)) return;
    syncRouteToPanes(loc.pathname, loc.search, loc.hash);
  }, [desktop, loc.pathname, loc.search, loc.hash]);
  // 外层不滚、不回弹、不缩放（feel.css）只在工作台在时生效：给 <html> 挂 cv-on，卸下时摘掉（登录页没有它，照常能滚）。
  useLayoutEffect(() => {
    const root: HTMLElement = document.documentElement;
    root.classList.add('cv-on');
    return () => root.classList.remove('cv-on');
  }, []);
  // 到了要去的地方（每次导航都换 key，点了当前这一页也算）：导航的高亮、进度条收起；排着的预取取消（只留正打开的话题）
  useLayoutEffect(() => {
    if (how === 'POP') cancelPendingGo();
    settleIntent(loc.pathname);
    abortPrefetch(topicOfPath(loc.pathname));
    if (!desktop || isSettingsPath(loc.pathname) || !isSplittableRoute(loc.pathname)) {
      setPollPath(loc.pathname);
    }
  }, [desktop, loc.key, loc.pathname, how]);
  // 多窗格在屏时按全部可见窗格的最紧急节拍驱动快照轮询
  const visibleSplitPanes: PaneSlot[] = useMemo(
    () => (desktop && !isSettingsPath(loc.pathname) && isSplittableRoute(loc.pathname) ? visiblePanesOf(paneState, viewportWidth) : []),
    [desktop, loc.pathname, paneState, viewportWidth],
  );
  useLayoutEffect(() => {
    if (!desktop || !visibleSplitPanes.length) return;
    setPollPages(visibleSplitPanes.map((p: PaneSlot) => paneTargetPathname(p.target)));
  }, [desktop, visibleSplitPanes]);
  // 首屏画出来以后，空闲时先取常去的几页与手机操作面板代码，不和首屏数据抢
  const ready: boolean = !!data;
  useEffect(() => {
    if (!ready) return;
    preloadPages();
    if (!desktop) {
      whenIdle(() => {
        void loadPhoneAction().catch(() => undefined);
      }, 2000);
    }
  }, [ready, desktop]);
  // 只看打开网页时的首屏：之后在页面间切换不再重排一轮预热（T870 Wave 3.5 复核）
  const [warmDelay] = useState<number>(() => warmupDelay(loc.pathname));
  useWarmup(warmDelay);
  useMatch('/');
  useChromeColor();
  // 冷启静默期：首份线上快照落地后再过 600 毫秒才放开动画、过渡和 FLIP（lib/bootQuiet.ts）；
  // 最多 3 秒：离线冷启（只有本地缓存、线上快照一直取不到）时不让动画一直关着
  const [booting, setBooting] = useState<boolean>(true);
  const snapTier: SnapshotTier = useSnapshotTier();
  const fetched: boolean = !!data && snapTier === 'live';
  const bootAt = useRef<number>(0);
  useEffect(() => {
    if (!booting) return undefined;
    if (!bootAt.current) bootAt.current = Date.now();
    const end = (): void => {
      endBootQuiet();
      setBooting(false);
    };
    const t: number = window.setTimeout(end, bootQuietLeft(fetched, bootAt.current, Date.now()));
    return () => window.clearTimeout(t);
  }, [booting, fetched]);
  useScrollMemory(paneState.focusedGroupId);
  // 手机冷启动：新设备首次打开根路径 `/` 默认进入消息大厅 `/lobby`（上次明确停在看板 `/` 则留在 `/`）；
  // 须用 useEffect（晚于父级 BrowserRouter 的 useLayoutEffect 注册 history.listen），避免地址变 `/lobby` 而路由状态滞留 `/`
  const initDesktop = useRef<boolean>(desktop);
  const bootRedirecting = useRef<boolean>(false);
  useEffect(() => {
    if (desktop || initDesktop.current || phoneBootDone) return;
    phoneBootDone = true;
    const target: string | null = resolvePhoneBootRoute(loc.pathname, loc.search, loc.hash, readSavedWorkPath());
    if (target) {
      bootRedirecting.current = true;
      void navigate(target, { replace: true });
    }
  }, [desktop, loc.pathname, loc.search, loc.hash, navigate]);
  // 线上快照落地后双端统一清理已删除的话题/专项标签与失效的冷启恢复路径（全部分组里正在取回的 ?fetch=1 归档话题豁免）；拿空的分组照常合拢
  useEffect(() => {
    if (!fetched || !data || (!data.topics.length && !data.projects.length)) return;
    const before: PaneLayoutStateV2 = getPaneLayout();
    const preserved: ReadonlySet<string> = collectPreservedTopicKeys(
      loc.pathname,
      getPreservedUnsyncedTopicKeys(),
      getFetchingTopicKeys(),
    );
    const keep: ReadonlySet<string> | undefined = collectFetchingTopicKeys(
      loc.pathname,
      loc.search,
      getWorkTabs(),
      preserved,
    );
    const topicKeys = new Set<string>(data.topics.map((t) => t.key));
    const projectKeys = new Set<string>(data.projects.map((p) => p.key));
    const after: PaneLayoutStateV2 = prunePaneTabs(topicKeys, projectKeys, keep, Boolean(data.butler_key), appKeys, browserTopicKeys);
    if (desktop && after !== before && isSplittableRoute(loc.pathname)) {
      const nextUrl: string = paneTargetPath(focusedPaneOf(after).target);
      if (nextUrl !== `${loc.pathname}${loc.search}`) {
        void navigate(nextUrl, { replace: true });
      }
    }
  }, [desktop, fetched, data, appKeys, browserTopicKeys, loc.pathname, loc.search, navigate]);

  // 手机端同步写入最近打开（workTabs.ts）与上次停留路由；已确认不存在的失效话题不写回，避免下次冷启陷入死循环
  useEffect(() => {
    if (desktop) return;
    if (bootRedirecting.current && loc.pathname === '/') return;
    bootRedirecting.current = false;
    const parsed: WorkTab | null = parseWorkRoute(loc.pathname);
    if (fetched && data && parsed?.type === 'topic' && !fetchWanted(loc.search) && !data.topics.some((t) => t.key === parsed.key)) {
      return;
    }
    syncRouteToPanes(loc.pathname, loc.search, loc.hash);
  }, [desktop, fetched, data, loc.pathname, loc.search, loc.hash]);
  // 切页按方向动一下（手机进出二级页左右推、一级页之间淡入；电脑轻轻淡入），手机键盘开着时工作台对齐可视区（pageMotion.ts）
  const pageRef = usePageMotion<HTMLElement>(!desktop);
  // 监听桌面视口与主区舞台净宽（供 1024 自动 52px 图标轨与 <880 软退单屏使用，不增违规 matchMedia 断点）
  useEffect(() => {
    if (!desktop || typeof window === 'undefined') return undefined;
    const sync = (): void => {
      const vw: number = window.innerWidth;
      const sw: number = pageRef.current?.clientWidth || Math.max(0, vw - 260);
      setSplitViewport(vw, sw);
    };
    sync();
    window.addEventListener('resize', sync);
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(sync);
    if (pageRef.current) ro?.observe(pageRef.current);
    return () => {
      window.removeEventListener('resize', sync);
      ro?.disconnect();
    };
  }, [desktop, pageRef]);
  const workTabs: readonly WorkTab[] = useWorkTabs();
  const closedWorkTabs = useClosedWorkTabs();
  const activeWorkTab: WorkTab | null = parseWorkRoute(loc.pathname);
  const activeTabId: string = activeWorkTab ? tabId(activeWorkTab) : '';
  const isCurrentPreview: boolean = desktop && Boolean(activeTabId) && workTabs.some((t: WorkTab) => tabId(t) === activeTabId && Boolean(t.preview));
  // 电脑临时预览标签自动转正：仅在当前页确为预览签时挂监听，且每类事件首行按实时预览态短路，日常滚动零 DOM 遍历
  useEffect(() => {
    if (!desktop || !isCurrentPreview) return undefined;
    const mainEl: HTMLElement | null = pageRef.current;
    if (!mainEl) return undefined;
    const tracker = createPreviewScrollTracker(40, 800);
    const inTabBar = (target: EventTarget | null): boolean =>
      target instanceof Element && Boolean(target.closest('.ptb, .sp-div, .gnr-rail, [data-preview-stay="1"]'));
    const inUnfocusedPane = (target: EventTarget | null): boolean => {
      if (!(target instanceof Element)) return false;
      const paneEl: HTMLElement | null = target.closest<HTMLElement>('.sp-stage.is-split > .kp[data-pane-id]');
      return Boolean(paneEl && paneEl.dataset.paneFocused !== '1');
    };
    const findScrollHost = (target: EventTarget | null): HTMLElement | null => {
      let cur: HTMLElement | null = target instanceof HTMLElement ? target : null;
      while (cur && cur !== mainEl) {
        if (cur.scrollHeight > cur.clientHeight + 4) return cur;
        cur = cur.parentElement;
      }
      return null;
    };
    const markScrollInput = (target: EventTarget | null): void => {
      if (!isWorkTabPreview(activeTabId)) return;
      if (inTabBar(target) || inUnfocusedPane(target)) return;
      const host: HTMLElement | null = findScrollHost(target);
      tracker.markUserInput(Date.now(), host, host?.scrollTop);
    };
    const onWheel = (e: Event): void => markScrollInput(e.target);
    const onTouch = (e: Event): void => markScrollInput(e.target);
    const onScroll = (e: Event): void => {
      if (!isWorkTabPreview(activeTabId)) return;
      const t: EventTarget | null = e.target;
      if (!(t instanceof HTMLElement) || inTabBar(t) || inUnfocusedPane(t)) return;
      if (tracker.onScroll(t, t.scrollTop, Date.now())) {
        promoteActivePreview(loc.pathname);
      }
    };
    const onPointerDown = (e: Event): void => {
      if (!isWorkTabPreview(activeTabId)) return;
      if (inTabBar(e.target) || inUnfocusedPane(e.target)) return;
      promoteActivePreview(loc.pathname);
    };
    const onInput = (e: Event): void => {
      if (!isWorkTabPreview(activeTabId)) return;
      if (inTabBar(e.target) || inUnfocusedPane(e.target)) return;
      promoteActivePreview(loc.pathname);
    };
    const onKeyDown = (e: KeyboardEvent): void => {
      if (!isWorkTabPreview(activeTabId)) return;
      if (inTabBar(e.target) || inUnfocusedPane(e.target) || e.metaKey || e.ctrlKey || e.altKey) return;
      if (isEditableElement(e.target)) {
        if (e.key.length === 1) promoteActivePreview(loc.pathname);
        return;
      }
      if (e.key === 'Enter' && e.target instanceof Element && e.target.closest('a[href], [role="link"]')) {
        promoteActivePreview(loc.pathname);
        return;
      }
      if (keyDir(e.key, e.shiftKey)) markScrollInput(e.target);
    };
    mainEl.addEventListener('wheel', onWheel, { capture: true, passive: true });
    mainEl.addEventListener('touchstart', onTouch, { capture: true, passive: true });
    mainEl.addEventListener('touchmove', onTouch, { capture: true, passive: true });
    mainEl.addEventListener('scroll', onScroll, { capture: true, passive: true });
    mainEl.addEventListener('pointerdown', onPointerDown, { capture: true, passive: true });
    mainEl.addEventListener('input', onInput, true);
    mainEl.addEventListener('keydown', onKeyDown, true);
    return () => {
      mainEl.removeEventListener('wheel', onWheel, true);
      mainEl.removeEventListener('touchstart', onTouch, true);
      mainEl.removeEventListener('touchmove', onTouch, true);
      mainEl.removeEventListener('scroll', onScroll, true);
      mainEl.removeEventListener('pointerdown', onPointerDown, true);
      mainEl.removeEventListener('input', onInput, true);
      mainEl.removeEventListener('keydown', onKeyDown, true);
    };
  }, [desktop, isCurrentPreview, activeTabId, pageRef, loc.pathname]);
  useKeyboardFit(!desktop);
  // 不让整页捏合、双击放大（pageMotion.ts）
  useNoZoom();
  // 手机端仅一级主屏（消息大厅 /lobby 与看板 /）显示底栏两标签；进入二级纯净全屏会话与设置等页后隐藏底栏
  const hideTabs: boolean = desktop || hidePhoneTabs(loc.pathname);
  const inSettings: boolean = isSettingsPath(loc.pathname);
  const showSide: boolean = desktop && !inSettings;
  // 页面在后台时常驻动画停下（.bg）。深浅色不在这里订阅（换主题由 store.ts 直接切 .cv 的 class，外壳不重画），画 className 时现读一次
  const [bg, setBg] = useState<boolean>(() => typeof document !== 'undefined' && document.visibilityState === 'hidden');
  useEffect(() => {
    const on = (): void => setBg(document.visibilityState === 'hidden');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  // 平台浮标在页面右下角时挂 has-plat-badge 并同步实测占底高度 --wm-inset（platformBadge.ts）；点掉浮标后立即回收
  const badgeOn: boolean = useBadgeOn();
  const badgeInset: number = useBadgeInset();
  const shellStyle: React.CSSProperties | undefined = badgeOn && badgeInset > 0
    ? ({ '--wm-inset': `${badgeInset}px` } as React.CSSProperties)
    : undefined;
  const cls: string = `cv${getUi().light ? ' light' : ''}${desktop ? '' : ' m'}${desktop && !wide ? ' narrow' : ''}${hideTabs ? ' notabs' : ''}${badgeOn ? ' has-plat-badge' : ''}${booting ? ' cv-boot' : ''}${bg ? ' bg' : ''}${isKeyboardOpen() ? ' kb-open' : ''}`;
  const dynamicKeep = useMemo<KeepDynamicSpec | undefined>(() => {
    if (!desktop) return undefined;
    return {
      slot: dynamicSlotOf,
      max: 6,
      evict: closedWorkTabs,
      render: renderDynamicSlot,
    };
  }, [desktop, closedWorkTabs]);

  const syncUrlFromSplit = useCallback((next: PaneLayoutStateV2, replace = false): void => {
    const focusedTarget: PaneTarget = focusedPaneOf(next).target;
    const nextUrl: string = paneTargetPath(focusedTarget);
    const curUrl: string = paneTargetHash(focusedTarget)
      ? `${loc.pathname}${loc.search}${loc.hash}`
      : `${loc.pathname}${loc.search}`;
    if (nextUrl !== curUrl) {
      void navigate(nextUrl, replace ? { replace: true } : undefined);
    }
  }, [loc.pathname, loc.search, loc.hash, navigate]);

  const onOpenInSplit = useCallback((target: PaneTarget): boolean => {
    const beforeFocusedId: string = getPaneLayout().focusedGroupId;
    const wt: WorkTab | null = targetToWorkTab(target);
    if (wt) {
      const hint = wt.type === 'topic' ? readTopicHint(wt.key) : null;
      openWorkTabPermanent(hint ? { ...wt, title: formatUnsyncedTabTitle(hint) } : wt);
    }
    if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
      const res = openTargetInGroup(target);
      syncUrlFromSplit(res.state);
      return false;
    }
    const next: PaneLayoutStateV2 = openTargetBeside(target);
    syncUrlFromSplit(next);
    return paneViewOf(next, viewportWidth) === 'split' && next.focusedGroupId !== beforeFocusedId;
  }, [syncUrlFromSplit, viewportWidth]);

  // 全局 Option/Alt + 点击任何站内工作链接直接分屏打开（侧栏、看板、问题卡上下文、对话内 T 号链接通用）
  const onShellClickCapture = useCallback((e: React.MouseEvent<HTMLDivElement>): void => {
    if (!desktop || !e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    const a: HTMLAnchorElement | null = (e.target as Element | null)?.closest<HTMLAnchorElement>('a[href]') ?? null;
    if (!a) return;
    const parsedPath = appPathFromAnchor(a);
    if (!parsedPath) return;
    const target: PaneTarget | null = parsePaneTarget(parsedPath.pathname, parsedPath.search, parsedPath.hash);
    if (!target) return;
    if (target.kind === 'topic') {
      const hint = parseTopicHintFromDataset(a.dataset);
      if (hint) rememberTopicHint(target.key, hint);
    }
    e.preventDefault();
    e.stopPropagation();
    cancelPendingGo();
    clearIntent();
    onOpenInSplit(target);
  }, [desktop, onOpenInSplit]);

  // 为桌面端构造可见分组的槽位列表与平铺舞台（每个分组按二叉树几何绝对定位，切换布局只换位置不换父节点）；手机端完全传 undefined 保持零改动
  const splitStageBundle = useMemo<{ visibleSlots?: VisiblePaneSlot[]; stage?: KeepStageProps }>(() => {
    if (!desktop) return {};
    const useSplitStage: boolean = !inSettings && isSplittableRoute(loc.pathname);
    const view = useSplitStage ? paneViewOf(paneState, viewportWidth) : 'single';
    const inSplitVisual: boolean = view !== 'single';
    const visGroups: PaneLeaf[] = useSplitStage ? visibleGroupsOf(paneState, viewportWidth) : [];
    const visPanes: PaneSlot[] = useSplitStage ? visiblePanesOf(paneState, viewportWidth) : [];
    const geometry = view === 'split' ? paneGeometry(paneState.root) : null;
    const boxOf = new Map<string, PaneBoxCss>(geometry ? geometry.leaves.map((l) => [l.id, l.css]) : []);

    const makePaneNav = (pane: PaneSlot) => (to: To | number, options?: NavigateOptions): void => {
      if (typeof to === 'number') {
        void navigate(to);
        return;
      }
      const rawPath: string = typeof to === 'string'
        ? to
        : `${to.pathname ?? paneTargetPathname(pane.target)}${to.search ?? ''}${to.hash ?? ''}`;
      const resolved: string = rawPath.startsWith('?')
        ? `${paneTargetPathname(pane.target)}${rawPath}`
        : rawPath;
      const target: PaneTarget | null = parsePaneTarget(resolved);
      if (!target) {
        void navigate(to, options);
        return;
      }
      const wt: WorkTab | null = targetToWorkTab(target);
      const samePaneTarget: boolean = paneTargetId(target) === paneTargetId(pane.target);
      if (wt && !(samePaneTarget && options?.replace)) openWorkTabPermanent(wt);
      const silentUnfocused: boolean = pane.id !== paneState.focusedGroupId && Boolean(options?.replace);
      const res = openTargetInGroup(target, {
        groupId: pane.id,
        flash: !silentUnfocused,
        preserveFocus: silentUnfocused,
      });
      if (!silentUnfocused) {
        syncUrlFromSplit(res.state, Boolean(options?.replace));
      }
    };

    const navByGroupId = new Map<string, (to: To | number, options?: NavigateOptions) => void>();
    const paneByGroupId = new Map<string, PaneSlot>();
    for (const pane of visPanes) {
      paneByGroupId.set(pane.id, pane);
      navByGroupId.set(pane.id, makePaneNav(pane));
    }

    const slots: VisiblePaneSlot[] | undefined = useSplitStage
      ? visPanes.map((pane: PaneSlot, idx: number): VisiblePaneSlot => {
          const isFocused: boolean = pane.id === paneState.focusedGroupId;
          const onFocusPane = (): void => {
            if (!inSplitVisual || pane.id === paneState.focusedGroupId) return;
            syncUrlFromSplit(focusPaneGroup(pane.id), true);
          };
          return {
            slotKey: paneSlotKey(pane.target),
            paneId: pane.id,
            paneIndex: idx + 1,
            inSplit: inSplitVisual,
            focused: isFocused,
            corner: cornerOfGroup(paneState, pane.id, viewportWidth),
            flashSeq: paneState.flashGroupId === pane.id ? paneState.flashSeq : undefined,
            location: resolvePaneLocation(pane, paneState.focusedGroupId, loc, paneLocCache.current),
            how,
            style: view === 'split' ? boxOf.get(pane.id) : view === 'maximized' ? FULL_BOX : undefined,
            onFocus: onFocusPane,
            navigateInPane: navByGroupId.get(pane.id),
            openInSplit: onOpenInSplit,
            overlay: <SplitDropOverlay paneId={pane.id} />,
          };
        })
      : undefined;

    // 每窗格独立 38px 标签栏：单屏（含 /new、/search 等非分屏页）在舞台顶占 38px，多屏按二叉树几何与各自窗格同变量绝对定位
    const stageTabs: React.ReactNode = inSettings
      ? null
      : useSplitStage
        ? visGroups.map((leaf: PaneLeaf) => {
            const box: PaneBoxCss | undefined = view === 'split' ? boxOf.get(leaf.id) : view === 'maximized' ? FULL_BOX : undefined;
            const barStyle: React.CSSProperties | undefined = box
              ? { left: box.left, top: box.top, width: box.width }
              : undefined;
            const pane: PaneSlot | undefined = paneByGroupId.get(leaf.id);
            return (
              <PaneTabBar
                key={leaf.id}
                leaf={leaf}
                focused={leaf.id === paneState.focusedGroupId}
                multiGroup={inSplitVisual}
                maximized={view === 'maximized'}
                flashSeq={paneState.flashGroupId === leaf.id ? paneState.flashSeq : undefined}
                style={barStyle}
                paneNav={navByGroupId.get(leaf.id)}
                onSwitchProjectSub={pane?.target.kind === 'project' ? (sub: string) => {
                  if (pane.target.kind !== 'project') return;
                  const updated: PaneTarget = sub ? { kind: 'project', key: pane.target.key, sub } : { kind: 'project', key: pane.target.key };
                  const res = openTargetInGroup(updated, { groupId: pane.id, flash: false });
                  syncUrlFromSplit(res.state);
                } : undefined}
              />
            );
          })
        : (
          <PaneTabBar
            key={focusedLeafOf(paneState).id}
            leaf={focusedLeafOf(paneState)}
            focused
            multiGroup={false}
            maximized={false}
            nonSplitPage
          />
        );

    // 每次劈分的比例挂成舞台上的 CSS 变量，各分组的位置用它们算；拖分割线时只改变量，不重画
    const stageStyle: React.CSSProperties | undefined = geometry
      ? (Object.fromEntries(geometry.sashes.map((sh) => [splitRatioVar(sh.id), String(sh.ratio)])) as React.CSSProperties)
      : undefined;

    const stageClass: string = view === 'split'
      ? 'sp-stage is-split'
      : view === 'maximized'
        ? 'sp-stage is-split is-max'
        : 'sp-stage is-single';

    const onStageDragOver: React.DragEventHandler<HTMLDivElement> = (e) => {
      const pending = getPendingHtmlDrag();
      if (!pending) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
      setSplitDrag({
        target: pending.target,
        label: pending.label,
        ...dragHoverAt(pending.target, e.clientX, e.clientY),
        clientX: e.clientX,
        clientY: e.clientY,
      });
    };

    const onStageDragLeave: React.DragEventHandler<HTMLDivElement> = (e) => {
      if (!getPendingHtmlDrag()) return;
      const rel = e.relatedTarget as Node | null;
      if (rel && stageRef.current?.contains(rel)) return;
      setSplitDrag(null);
    };

    const onStageDrop: React.DragEventHandler<HTMLDivElement> = (e) => {
      const pending = getPendingHtmlDrag();
      let target: PaneTarget | null = pending?.target ?? null;
      if (!target) {
        const raw: string = e.dataTransfer.getData('application/x-covey-pane');
        if (raw) {
          try {
            target = parseTargetObj(JSON.parse(raw));
          } catch {
            target = null;
          }
        }
      }
      setPendingHtmlDrag(null);
      setSplitDrag(null);
      if (!target) return;
      e.preventDefault();
      e.stopPropagation();
      const hover = dragHoverAt(target, e.clientX, e.clientY);
      if (hover.tabInsert) {
        const before = getPaneLayout();
        const next = dropOnTabBar(target, hover.tabInsert.groupId, hover.tabInsert.index);
        notifyEvictedTabs(before, next, snapDataRef.current);
        syncUrlFromSplit(next);
        return;
      }
      if (!hover.hoverGroupId || !hover.hoverZone || !hover.plan) return;
      const before = getPaneLayout();
      const next = dropOnPaneGroup(target, hover.hoverGroupId, hover.hoverZone);
      notifyEvictedTabs(before, next, snapDataRef.current);
      syncUrlFromSplit(next);
    };

    return {
      visibleSlots: slots,
      stage: {
        className: stageClass,
        style: stageStyle,
        stageRef,
        tabs: stageTabs,
        extras: view === 'split' ? <SplitSashes root={paneState.root} stageRef={stageRef} /> : null,
        onDragOver: onStageDragOver,
        onDragLeave: onStageDragLeave,
        onDrop: onStageDrop,
      },
    };
  }, [desktop, inSettings, loc, how, paneState, viewportWidth, navigate, syncUrlFromSplit, onOpenInSplit]);
  if (isLoading && !isDirectApp) {
    // 首屏骨架按设备与页面结构画（设置页不画侧栏、工作区留出 40px 标签栏占位），避免加载完后主区跳动
    return (
      <div className={cls} style={shellStyle} data-testid="first-load">
        <div className="app">
          {showSide ? (
            <div className={`side${sideMini ? ' mini' : ''}`} style={{ gap: 12, paddingTop: 16 }}>
              <Skeleton className="h-6 w-24 animate-none" />
              <Skeleton className="h-8 w-full animate-none" />
              <Skeleton className="h-7 w-full animate-none" />
              <Skeleton className="h-7 w-3/4 animate-none" />
            </div>
          ) : null}
          <main className="main">
            {showSide ? <div className="ptb" aria-hidden="true" /> : null}
            <div className={desktop ? 'hd' : 'mtop'}>
              <Skeleton className="h-5 w-24 animate-none" />
            </div>
            <div className="boot">
              <Skeleton className="h-32 w-full animate-none" />
              <Skeleton className="h-20 w-full animate-none" />
              <Skeleton className="h-20 w-full animate-none" />
            </div>
          </main>
        </div>
        <Toaster />
      </div>
    );
  }
  if (isError && !data && !isDirectApp) {
    return (
      <div className={cls} style={shellStyle}>
        <div role="alert" style={{ display: 'grid', placeContent: 'center', justifyItems: 'center', height: '100dvh', gap: 10, padding: 24, textAlign: 'center' }}>
          <b style={{ fontSize: 16, color: 'var(--t1)' }}>工作台的数据没读到</b>
          <p style={{ color: 'var(--t2)', maxWidth: 420, margin: 0 }}>{loadErrorText(error)}。看板和话题暂时出不来；飞书里的话题照常，不受影响。</p>
          <p style={{ color: 'var(--t3)', maxWidth: 420, margin: 0 }}>点“重试”再读一次；一直不行，检查一下本机 Covey 服务是否在运行，或稍后刷新重试。</p>
          <Button variant="secondary" size="sm" onClick={() => refetch()}>
            重试
          </Button>
        </div>
        <Toaster />
      </div>
    );
  }
  return (
    <div className={cls} style={shellStyle} onClickCapture={onShellClickCapture}>
      <div className="app">
        {showSide ? <SideArea /> : null}
        <main className="main" ref={pageRef}>
          {showSide ? <PaneShortcuts /> : null}
          <NavProgress />
          <OfflineBar />
          <div className={`ws-body${inSettings ? ' is-settings' : ''}`} data-testid="workspace-body">
            <KeepAlivePool
              specs={desktop ? KEEP_DESKTOP : KEEP_PHONE}
              dynamic={dynamicKeep}
              location={loc}
              how={how}
              fallback={<Outlet />}
              visibleSlots={splitStageBundle.visibleSlots}
              stage={splitStageBundle.stage}
            />
            {desktop ? <GlobalNoteRail hidden={inSettings} /> : null}
          </div>
        </main>
        {!desktop && !hideTabs ? <TabBar /> : null}
      </div>
      <ProjectAvatarPicker />
      <AvatarLightbox />
      <QuickSwitch />
      <BrowserShellSync desktop={desktop} viewportWidth={viewportWidth} snapRef={snapDataRef} />
      {desktop ? <SplitDragGhost /> : null}
      {desktop ? null : <PhoneActionSheet />}
      <Toaster />
    </div>
  );
};

export default Shell;
// 页头和同步点搬进了 Head.tsx、Sidebar.tsx（T1171）：页面照旧从这里取，它们留在外壳这一包里
export { Head } from './Head';
export { SyncDot } from './Sidebar';
