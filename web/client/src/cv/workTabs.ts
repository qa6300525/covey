/**
 * 工作标签的类型与纯函数，外加手机冷启恢复用的「上次停留路径」。
 *
 * 标签本身归窗格分组所有：每个分组自带一组标签与当前标签，运行时状态、持久化与迁移都在 splitLayout.ts。
 * 这里只放与分组无关的东西：标签长什么样、路径怎么互转、单个分组内一列标签怎么增删转正，以及键盘快捷键判定。
 */
import { useSyncExternalStore } from 'react';
import { docRoutePath, isDocKeyValid, parseDocKey, parseDocRoute } from './docRoute';

export type WorkTabKind = 'topic' | 'project' | 'butler' | 'activity' | 'app' | 'doc' | 'browser' | 'new';

/** 内置网页标签由谁在操作：人自己点，或 Harness 的 CUA 在跑（界面上要能看见、停得下、接得过来） */
export type BrowserControlMode = 'human' | 'cua';
export type BrowserControlState = 'watching' | 'agent' | 'need_human' | 'human';
export type BrowserConnTierMeta = 'live' | 'progress' | 'unconfigured';

/** 内置网页标签的附加信息；标签 key 是这页网页会话的稳定标识，url 会随浏览变化 */
export interface BrowserTabMeta {
  url: string;
  controlMode: BrowserControlMode;
  /** 这页网页替哪个话题跑（CUA 验收页等）；人自己开的网页可以不绑 */
  boundTopicKey?: string;
  /** 最近一次已知的网页四态（冷刷新后标签栏可先沿用） */
  control?: BrowserControlState;
  /** 最近一次已知的连接档位（直连实时 / 看进度 / 未配置直连） */
  connTier?: BrowserConnTierMeta;
}

/** 标签当前停在页面里的哪一处：专项子视图、查询参数与锚点。同一标签切走再切回时回到原处 */
export interface TabRoute {
  sub?: string;
  search?: string;
  hash?: string;
}

export interface WorkTab {
  type: WorkTabKind;
  key: string;
  preview?: boolean;
  /** 可选持久化展示标题（供产物签等冷刷新后在内存缓存清空时仍显示真实文件名） */
  title?: string;
  route?: TabRoute;
  browser?: BrowserTabMeta;
}

const TAB_KINDS: ReadonlySet<string> = new Set<WorkTabKind>(['topic', 'project', 'butler', 'activity', 'app', 'doc', 'browser', 'new']);

export function cleanTabTitle(raw: unknown): string | undefined {
  if (typeof raw !== 'string') return undefined;
  const trimmed: string = raw.trim().slice(0, 200);
  return trimmed || undefined;
}

function normalizeSearch(raw: string): string {
  if (!raw || raw === '?') return '';
  return raw.startsWith('?') ? raw : `?${raw}`;
}

function normalizeHash(raw: string): string {
  if (!raw || raw === '#') return '';
  return raw.startsWith('#') ? raw : `#${raw}`;
}

/** 整理标签停留位置：空字段去掉，全空返回 undefined（标签上不留空壳） */
export function cleanTabRoute(raw: unknown): TabRoute | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const o = raw as Record<string, unknown>;
  const sub: string = typeof o.sub === 'string' && o.sub.startsWith('/') && o.sub !== '/' ? o.sub : '';
  const search: string = typeof o.search === 'string' ? normalizeSearch(o.search) : '';
  const hash: string = typeof o.hash === 'string' ? normalizeHash(o.hash) : '';
  if (!sub && !search && !hash) return undefined;
  return { ...(sub ? { sub } : {}), ...(search ? { search } : {}), ...(hash ? { hash } : {}) };
}

/** 整理内置网页标签的附加信息（存储里读回来的不可信，一次校验） */
export function cleanBrowserMeta(raw: unknown): BrowserTabMeta | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const o = raw as Record<string, unknown>;
  const url: string = typeof o.url === 'string' ? o.url.slice(0, 4000) : '';
  const controlMode: BrowserControlMode = o.controlMode === 'cua' ? 'cua' : 'human';
  const bound: string = typeof o.boundTopicKey === 'string' ? o.boundTopicKey : '';
  const control: BrowserControlState | undefined = (
    o.control === 'watching'
    || o.control === 'agent'
    || o.control === 'need_human'
    || o.control === 'human'
  ) ? o.control : undefined;
  const connTier: BrowserConnTierMeta | undefined = (
    o.connTier === 'live'
    || o.connTier === 'progress'
    || o.connTier === 'unconfigured'
  ) ? o.connTier : undefined;
  return {
    url,
    controlMode,
    ...(bound ? { boundTopicKey: bound } : {}),
    ...(control ? { control } : {}),
    ...(connTier ? { connTier } : {}),
  };
}

export function makeWorkTab(
  type: WorkTabKind,
  key: string,
  opts?: { preview?: boolean; title?: string; route?: TabRoute; browser?: BrowserTabMeta },
): WorkTab {
  const title: string | undefined = cleanTabTitle(opts?.title);
  const route: TabRoute | undefined = cleanTabRoute(opts?.route);
  const browser: BrowserTabMeta | undefined = type === 'browser' ? (cleanBrowserMeta(opts?.browser) ?? { url: '', controlMode: 'human' }) : undefined;
  return {
    type,
    key,
    ...(opts?.preview ? { preview: true } : {}),
    ...(title ? { title } : {}),
    ...(route ? { route } : {}),
    ...(browser ? { browser } : {}),
  };
}

/** 同一张标签换上新的属性（预览态、标题、停留位置、网页信息），没给的沿用原值 */
function retab(prev: WorkTab, patch: { preview?: boolean; title?: string; route?: TabRoute | null; browser?: BrowserTabMeta }): WorkTab {
  return makeWorkTab(prev.type, prev.key, {
    preview: patch.preview ?? prev.preview,
    title: patch.title ?? prev.title,
    route: patch.route === null ? undefined : (patch.route ?? prev.route),
    browser: patch.browser ?? prev.browser,
  });
}

export const WORK_TABS_KEY = 'covey.workTabs.v1';
export const LAST_WORK_KEY = 'covey.lastWorkPath.v1';
/** 每个窗格分组最多挂几个标签（超出时挤掉最早打开的那个） */
export const MAX_WORK_TABS = 12;

export const tabId = (t: Pick<WorkTab, 'type' | 'key'>): string => `${t.type}:${t.key}`;

export const tabPath = (t: Pick<WorkTab, 'type' | 'key'>): string => {
  if (t.type === 'butler') return '/butler';
  if (t.type === 'activity') return '/activity';
  if (t.type === 'new') return '/new';
  if (t.type === 'project') return `/projects/${encodeURIComponent(t.key)}`;
  if (t.type === 'browser') return `/browser/${encodeURIComponent(t.key)}`;
  if (t.type === 'app') {
    const slash: number = t.key.indexOf('/');
    if (slash > 0 && slash < t.key.length - 1) {
      return `/apps/${encodeURIComponent(t.key.slice(0, slash))}/${encodeURIComponent(t.key.slice(slash + 1))}`;
    }
    return `/apps/${t.key}`;
  }
  if (t.type === 'doc') return docRoutePath(t.key);
  return `/topics/${encodeURIComponent(t.key)}`;
};

function decodeSegment(raw: string): string | null {
  try {
    return decodeURIComponent(raw) || null;
  } catch {
    return null;
  }
}

/** 把路径解析成可挂进工作标签的项（话题页、专项页、管家页、全部动态页、工作台应用页、文档页或内置网页）；看板、设置等不是工作标签 */
export function parseWorkRoute(pathname: string): WorkTab | null {
  if (pathname === '/butler') return { type: 'butler', key: 'butler' };
  if (pathname === '/activity') return { type: 'activity', key: 'activity' };
  if (pathname === '/new') return { type: 'new', key: 'new' };
  const am: RegExpMatchArray | null = /^\/apps\/([^/]+)\/([^/]+)(?:\/|$)/u.exec(pathname);
  if (am) {
    const pluginId: string | null = decodeSegment(am[1]);
    const entryId: string | null = decodeSegment(am[2]);
    if (!pluginId || !entryId) return null;
    if (!pluginId.includes('/') && !entryId.includes('/')) {
      return { type: 'app', key: `${pluginId}/${entryId}` };
    }
  }
  const dm = parseDocRoute(pathname);
  if (dm) return { type: 'doc', key: dm.key };
  const bm: RegExpMatchArray | null = /^\/browser\/([^/]+)$/u.exec(pathname);
  if (bm) {
    const key: string | null = decodeSegment(bm[1]);
    return key ? { type: 'browser', key } : null;
  }
  const tm: RegExpMatchArray | null = /^\/topics\/([^/]+)$/u.exec(pathname);
  if (tm) {
    const key: string | null = decodeSegment(tm[1]);
    return key ? { type: 'topic', key } : null;
  }
  const pm: RegExpMatchArray | null = /^\/projects\/([^/]+)(?:\/|$)/u.exec(pathname);
  if (pm) {
    const key: string | null = decodeSegment(pm[1]);
    return key ? { type: 'project', key } : null;
  }
  return null;
}

export const isSettingsPath = (pathname: string): boolean => pathname === '/settings' || pathname.startsWith('/settings/');

/** 能否作为手机再次打开时自动恢复的工作路由：排除设置、新话题草稿、搜索与旧跳板路径 */
export function isRestorableWorkPath(path: string): boolean {
  if (!path.startsWith('/')) return false;
  const pathname: string = path.split(/[?#]/u)[0] || '/';
  if (isSettingsPath(pathname)) return false;
  if (pathname === '/new' || pathname === '/search' || pathname === '/schedules' || pathname === '/memory') return false;
  return true;
}

/** 手机冷启动进入根路径 `/` 时的落页决策（纯函数，供单测）：
 *  - 新设备首次打开或上次停在非看板路由：默认进入手机一级「消息」大厅 `/lobby`；
 *  - 上次明确停在看板 `/` 并刷新：留在看板 `/`；
 *  - 带参数、锚点或深链直接进入具体会话/页面：保持原路由不跳转。 */
export function resolvePhoneBootRoute(pathname: string, search: string, hash: string, savedPath: string | null): string | null {
  if (pathname !== '/' || search || hash) return null;
  if (savedPath === '/') return null;
  return '/lobby';
}

/* ---------- 单个分组内一列标签的纯函数 ---------- */

const isNeedHumanBrowserTab = (x: WorkTab): boolean =>
  x.type === 'browser' && x.browser?.control === 'need_human';

function dropOldestTab(next: WorkTab[], skipPreview = false): void {
  let dropIdx: number = next.findIndex(
    (x: WorkTab) => (!skipPreview || !x.preview) && !isNeedHumanBrowserTab(x),
  );
  if (dropIdx < 0 && skipPreview) {
    dropIdx = next.findIndex((x: WorkTab) => !x.preview);
  }
  if (dropIdx < 0) {
    dropIdx = next.findIndex((x: WorkTab) => !isNeedHumanBrowserTab(x));
  }
  next.splice(dropIdx >= 0 ? dropIdx : 0, 1);
}

/** 往标签列表里加入一项：已存在则保持原位置与预览态不变（若提供了新标题则顺带补全），超出上限则移除最早打开的那一项 */
export function addTab(tabs: readonly WorkTab[], item: WorkTab, max: number = MAX_WORK_TABS): WorkTab[] {
  const id: string = tabId(item);
  const incomingTitle: string | undefined = cleanTabTitle(item.title);
  const existIdx: number = tabs.findIndex((x: WorkTab) => tabId(x) === id);
  if (existIdx >= 0) {
    const prev: WorkTab = tabs[existIdx];
    if (!incomingTitle || prev.title === incomingTitle) return [...tabs];
    const next: WorkTab[] = [...tabs];
    next[existIdx] = retab(prev, { title: incomingTitle });
    return next;
  }
  const next: WorkTab[] = [...tabs, makeWorkTab(item.type, item.key, { title: incomingTitle, route: item.route, browser: item.browser })];
  while (next.length > max) dropOldestTab(next);
  return next;
}

/** 单击侧栏以临时预览签打开：已在栏中则保持原位和原状态；否则原地替换唯一的普通预览签（不顶掉请你接手的网页签），无预览签则追加到末尾 */
export function openPreviewTab(tabs: readonly WorkTab[], item: WorkTab, max: number = MAX_WORK_TABS): WorkTab[] {
  const id: string = tabId(item);
  const incomingTitle: string | undefined = cleanTabTitle(item.title);
  const existIdx: number = tabs.findIndex((x: WorkTab) => tabId(x) === id);
  if (existIdx >= 0) {
    const prev: WorkTab = tabs[existIdx];
    if (!incomingTitle || prev.title === incomingTitle) return [...tabs];
    const next: WorkTab[] = [...tabs];
    next[existIdx] = retab(prev, { title: incomingTitle });
    return next;
  }
  const next: WorkTab[] = [...tabs];
  const prevIdx: number = next.findIndex((x: WorkTab) => Boolean(x.preview) && !isNeedHumanBrowserTab(x));
  const entry: WorkTab = makeWorkTab(item.type, item.key, { preview: true, title: incomingTitle, route: item.route, browser: item.browser });
  if (prevIdx >= 0) {
    next[prevIdx] = entry;
    return next;
  }
  next.push(entry);
  while (next.length > max) dropOldestTab(next, true);
  return next;
}

/** 以常驻签打开：若已在栏中且是预览签则原地转正，否则追加为常驻签 */
export function openPermanentTab(tabs: readonly WorkTab[], item: WorkTab, max: number = MAX_WORK_TABS): WorkTab[] {
  const id: string = tabId(item);
  const incomingTitle: string | undefined = cleanTabTitle(item.title);
  const idx: number = tabs.findIndex((x: WorkTab) => tabId(x) === id);
  if (idx >= 0) {
    const prev: WorkTab = tabs[idx];
    const nextTitle: string | undefined = incomingTitle ?? prev.title;
    if (!prev.preview && nextTitle === prev.title) return [...tabs];
    const next: WorkTab[] = [...tabs];
    next[idx] = retab(prev, { preview: false, title: nextTitle });
    return next;
  }
  const next: WorkTab[] = [...tabs, makeWorkTab(item.type, item.key, { title: incomingTitle, route: item.route, browser: item.browser })];
  while (next.length > max) dropOldestTab(next);
  return next;
}

/** 把指定预览签原地转为常驻签（未命中或原本已常驻时返回原数组引用） */
export function promotePreviewTab(tabs: readonly WorkTab[], target: WorkTab | string): WorkTab[] {
  const id: string = typeof target === 'string' ? target : tabId(target);
  const idx: number = tabs.findIndex((x: WorkTab) => tabId(x) === id && Boolean(x.preview));
  if (idx < 0) return tabs as WorkTab[];
  const next: WorkTab[] = [...tabs];
  next[idx] = retab(next[idx], { preview: false });
  return next;
}

/** 更新列表里某张标签的属性（停留位置以传入为准：传 null 清掉；标题、网页信息没给的沿用原值）；没变化返回原数组引用 */
export function patchTab(
  tabs: readonly WorkTab[],
  id: string,
  patch: { preview?: boolean; title?: string; route?: TabRoute | null; browser?: BrowserTabMeta },
): WorkTab[] {
  const idx: number = tabs.findIndex((x: WorkTab) => tabId(x) === id);
  if (idx < 0) return tabs as WorkTab[];
  const prev: WorkTab = tabs[idx];
  const nextTab: WorkTab = retab(prev, patch);
  if (sameTab(prev, nextTab)) return tabs as WorkTab[];
  const next: WorkTab[] = [...tabs];
  next[idx] = nextTab;
  return next;
}

/** 两张标签的全部可见属性是否一致（持久化与订阅据此判定有没有变化） */
export function sameTab(a: WorkTab, b: WorkTab): boolean {
  return tabId(a) === tabId(b)
    && Boolean(a.preview) === Boolean(b.preview)
    && (a.title ?? '') === (b.title ?? '')
    && (a.route?.sub ?? '') === (b.route?.sub ?? '')
    && (a.route?.search ?? '') === (b.route?.search ?? '')
    && (a.route?.hash ?? '') === (b.route?.hash ?? '')
    && (a.browser?.url ?? '') === (b.browser?.url ?? '')
    && (a.browser?.controlMode ?? '') === (b.browser?.controlMode ?? '')
    && (a.browser?.boundTopicKey ?? '') === (b.browser?.boundTopicKey ?? '')
    && (a.browser?.control ?? '') === (b.browser?.control ?? '')
    && (a.browser?.connTier ?? '') === (b.browser?.connTier ?? '');
}

/** 拖拽重排标签顺序（不越界、无变化时保持原数组引用） */
export function reorderTabs(tabs: readonly WorkTab[], fromId: string, toIdx: number): WorkTab[] {
  const fromIdx: number = tabs.findIndex((x: WorkTab) => tabId(x) === fromId);
  if (fromIdx < 0 || tabs.length < 2) return tabs as WorkTab[];
  const clamped: number = Math.max(0, Math.min(tabs.length - 1, Math.round(toIdx)));
  if (fromIdx === clamped) return tabs as WorkTab[];
  const next: WorkTab[] = [...tabs];
  const [moved] = next.splice(fromIdx, 1);
  next.splice(clamped, 0, moved);
  return next;
}

/** 校验单条持久化路径在最新快照下是否仍然有效（清理失效话题/专项冷启死循环） */
export function isWorkPathValid(
  path: string,
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): boolean {
  const pathname: string = path.split(/[?#]/u)[0] || '/';
  const tab: WorkTab | null = parseWorkRoute(pathname);
  return tab ? isTabValid(tab, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys) : true;
}

/** 单张标签在最新快照下是否还有效：话题、专项、管家、已启用应用与绑定话题的内置网页以服务端为准，全部动态不依赖快照 */
export function isTabValid(
  t: Pick<WorkTab, 'type' | 'key'> & { browser?: BrowserTabMeta },
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): boolean {
  switch (t.type) {
    case 'butler': return hasButler;
    case 'activity':
    case 'new': return true;
    case 'browser': {
      const bound: string = t.browser?.boundTopicKey ?? '';
      if (bound) {
        return topicKeys.has(bound) || Boolean(keepTopicKeys?.has(bound)) || Boolean(browserTopicKeys?.has(bound));
      }
      if (browserTopicKeys) {
        return browserTopicKeys.has(t.key) || topicKeys.has(t.key) || Boolean(keepTopicKeys?.has(t.key));
      }
      return true;
    }
    case 'app': return appKeys ? appKeys.has(t.key) : true;
    case 'doc': return isDocKeyValid(t.key, topicKeys, projectKeys, keepTopicKeys);
    case 'topic': return topicKeys.has(t.key) || Boolean(keepTopicKeys?.has(t.key));
    case 'project': return projectKeys.has(t.key);
  }
}

/** 快照加载后清理已不存在的话题、专项、管家、已停用应用或失效绑定话题的内置网页标签（正在 ?fetch=1 取回的老话题按 keepTopicKeys 豁免） */
export function pruneTabs(
  tabs: readonly WorkTab[],
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): WorkTab[] {
  const next: WorkTab[] = tabs.filter((t: WorkTab) => isTabValid(t, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys));
  return next.length === tabs.length ? (tabs as WorkTab[]) : next;
}

/** 校验并还原一列持久化标签：类型不认识、key 为空、重复的丢掉，最多保留一个预览签 */
export function parseTabList(raw: unknown, max: number = MAX_WORK_TABS): WorkTab[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: WorkTab[] = [];
  let hasPreview = false;
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const o = item as Record<string, unknown>;
    const type = o.type;
    const key = o.key;
    if (typeof type !== 'string' || !TAB_KINDS.has(type) || typeof key !== 'string' || !key) continue;
    if (type === 'doc' && !parseDocKey(key)) continue;
    const preview: boolean = Boolean(o.preview) && !hasPreview;
    if (preview) hasPreview = true;
    const t: WorkTab = makeWorkTab(type as WorkTabKind, key, {
      preview,
      title: cleanTabTitle(o.title),
      route: cleanTabRoute(o.route),
      browser: cleanBrowserMeta(o.browser),
    });
    const id: string = tabId(t);
    if (seen.has(id)) continue;
    seen.add(id);
    out.push(t);
    if (out.length >= max) break;
  }
  return out;
}

/** 校验并还原本地持久化的标签数组（旧版 covey.workTabs.v1 的格式） */
export function parseStoredTabs(raw: string | null): WorkTab[] {
  if (!raw) return [];
  try {
    return parseTabList(JSON.parse(raw));
  } catch {
    return [];
  }
}

/* ---------- 上次停留路径（手机冷启恢复与设置页「回到刚才」） ---------- */

let lastWorkPathState: string = (() => {
  try {
    const v: string | null = typeof window === 'undefined' ? null : window.localStorage.getItem(LAST_WORK_KEY);
    return v && v.startsWith('/') && !isSettingsPath(v) ? v : '/';
  } catch {
    return '/';
  }
})();

let lastWorkPersisted: boolean = (() => {
  try {
    return typeof window !== 'undefined' && window.localStorage.getItem(LAST_WORK_KEY) !== null;
  } catch {
    return false;
  }
})();

const workPathListeners = new Set<() => void>();
const STORAGE_FLUSH_MS = 120;
let lastWorkDirty = false;
let storageFlushTimer: ReturnType<typeof setTimeout> | null = null;
let storageFlushUnloadBound = false;

/** 读取本设备持久化保存的上次停留工作路径；首次打开返回 null */
export function readSavedWorkPath(): string | null {
  if (lastWorkDirty) {
    return isRestorableWorkPath(lastWorkPathState) ? lastWorkPathState : '/';
  }
  try {
    if (typeof window === 'undefined') return null;
    const raw: string | null = window.localStorage.getItem(LAST_WORK_KEY);
    if (raw === null) return null;
    return isRestorableWorkPath(raw) ? raw : '/';
  } catch {
    return null;
  }
}

/** 立即将挂起的上次停留路径写入 localStorage（页面隐藏/卸载与单测调用） */
export function flushLastWorkPath(): void {
  if (storageFlushTimer !== null) {
    if (typeof window !== 'undefined' && typeof window.clearTimeout === 'function') {
      window.clearTimeout(storageFlushTimer as unknown as number);
    } else {
      clearTimeout(storageFlushTimer);
    }
    storageFlushTimer = null;
  }
  if (!lastWorkDirty) return;
  lastWorkDirty = false;
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(LAST_WORK_KEY, lastWorkPathState);
  } catch {
    // 隐私模式或存储配额满：这次不落盘，下次停留再试
  }
}

function scheduleLastWorkFlush(): void {
  if (typeof window === 'undefined') return;
  if (!storageFlushUnloadBound && typeof window.addEventListener === 'function') {
    storageFlushUnloadBound = true;
    window.addEventListener('pagehide', flushLastWorkPath);
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushLastWorkPath();
      });
    }
  }
  if (storageFlushTimer !== null) return;
  storageFlushTimer = window.setTimeout(flushLastWorkPath, STORAGE_FLUSH_MS) as unknown as ReturnType<typeof setTimeout>;
}

function saveLastWorkPath(path: string): void {
  if (!isRestorableWorkPath(path)) return;
  if (path === lastWorkPathState && lastWorkPersisted) return;
  lastWorkPathState = path;
  lastWorkPersisted = true;
  lastWorkDirty = true;
  scheduleLastWorkFlush();
  workPathListeners.forEach((fn: () => void) => fn());
}

/** 记下这次停留的路径（设置页不算） */
export function rememberWorkPath(pathname: string, search = ''): void {
  if (!isSettingsPath(pathname)) saveLastWorkPath(`${pathname}${search}`);
}

/** 快照到达后，上次停留路径已失效（话题、专项被删）时退回看板，避免下次冷启落进死页 */
export function pruneLastWorkPath(
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): void {
  if (lastWorkPersisted && !isWorkPathValid(lastWorkPathState, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys)) {
    saveLastWorkPath('/');
  }
}

/** 确认当前话题已不存在时立即清掉上次停留路径，避免下次手机冷启再次落入失效死页 */
export function clearInvalidLastWorkPath(pathname: string): void {
  const curPath: string = lastWorkPathState.split(/[?#]/u)[0] || '/';
  if (curPath === pathname) saveLastWorkPath('/');
}

export const getLastWorkPath = (): string => lastWorkPathState;

export function useLastWorkPath(): string {
  return useSyncExternalStore(
    (cb: () => void) => {
      workPathListeners.add(cb);
      return () => workPathListeners.delete(cb);
    },
    () => lastWorkPathState,
  );
}

/* ---------- 工作标签页快捷键（参考浏览器体验；切签只在当前聚焦窗格分组自己的标签里转） ---------- */

export interface TabShortcutKeyEvent {
  key: string;
  code?: string;
  keyCode?: number;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  isComposing?: boolean;
}

export type TabShortcutAction =
  | { type: 'switch'; tab: WorkTab }
  | { type: 'close'; tab: WorkTab };

export function isMacPlatform(): boolean {
  if (typeof navigator === 'undefined') return false;
  const uaDataPlatform: string = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData?.platform ?? '';
  return /mac|iphone|ipad|ipod/iu.test(`${uaDataPlatform} ${navigator.platform ?? ''} ${navigator.userAgent ?? ''}`);
}

/**
 * 判定键盘事件是否处于中文输入法真实组字期而须避让快捷键：
 * - 正在组字（e.isComposing 或外层 compositionstart/end 跟踪的 composing）一律放行给输入法；
 * - 中文输入法开启但处于空闲态时，macOS/Chromium 常将带 Alt/Ctrl/Meta 的快捷键报成 key='Process' + keyCode=229 + 物理 code，
 *   只要带有明确快捷键修饰键与物理键码 e.code 且未在组字，不得按 keyCode===229 一刀切拦截。
 */
export function isShortcutBlockedByIme(e: TabShortcutKeyEvent, composing = false): boolean {
  if (composing || e.isComposing) return true;
  if (e.keyCode !== 229) return false;
  const hasShortcutMod: boolean = Boolean(e.altKey || e.ctrlKey || e.metaKey);
  const hasPhysicalCode: boolean = typeof e.code === 'string' && e.code.length > 0;
  return !(hasShortcutMod && hasPhysicalCode);
}

/**
 * 自愈残留的输入法组字标记：若输入框在组字中途被卸载而漏发 compositionend/blur，
 * 后续收到带修饰键且浏览器明确标明未在组字（!e.isComposing && e.keyCode !== 229）的按键时自动清零。
 */
export function shouldHealStaleComposing(e: TabShortcutKeyEvent, composing: boolean): boolean {
  if (!composing) return false;
  if (!(e.altKey || e.ctrlKey || e.metaKey)) return false;
  return !e.isComposing && e.keyCode !== 229;
}

/**
 * 纯内存快筛当前键盘事件是否可能命中工作标签栏或分屏快捷键：
 * 日常打字与无关组合键直接跳过 isInModalOverlay 的 DOM 查询与强制同步布局。
 */
export function mightBeWorkBarShortcut(e: TabShortcutKeyEvent, mac: boolean): boolean {
  if (!(e.altKey || e.ctrlKey || e.metaKey)) return false;
  const code: string = e.code ?? '';
  if (e.ctrlKey && !e.altKey && !e.metaKey) {
    if (code === 'Tab' || e.key === 'Tab') return true;
    if (mac && !e.shiftKey) {
      return code === 'KeyW' || (!code && (e.key === 'w' || e.key === 'W' || e.key === '\u0017'));
    }
    return false;
  }
  if (mac && e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey) {
    return /^Digit[1-9]$/u.test(code) || /^[1-9]$/u.test(e.key);
  }
  if (e.altKey && !e.ctrlKey && !e.metaKey) {
    if (e.shiftKey) {
      if (code === 'Enter' || code === 'NumpadEnter' || code === 'KeyW') return true;
      return !mac && (code === 'ArrowLeft' || code === 'ArrowRight' || code === 'ArrowUp' || code === 'ArrowDown');
    }
    if (
      code === 'KeyW'
      || (!code && (e.key === 'w' || e.key === 'W' || e.key === '∑'))
      || /^Digit[1-9]$/u.test(code)
      || /^[1-9]$/u.test(e.key)
      || code === 'BracketLeft'
      || code === 'BracketRight'
      || code === 'Backslash'
    ) {
      return true;
    }
    return mac && (code === 'ArrowLeft' || code === 'ArrowRight' || code === 'ArrowUp' || code === 'ArrowDown');
  }
  return false;
}

/** 物理数字键 1–9（优先用 e.code 避开 macOS Option+数字 产出 ¡™£¢ 等字符） */
function digitFromEvent(e: TabShortcutKeyEvent): number | null {
  const code: string = e.code ?? '';
  if (/^Digit[1-9]$/u.test(code)) return Number(code.slice(5));
  if (/^[1-9]$/u.test(e.key)) return Number(e.key);
  return null;
}

/** 按住 Option/Alt 时盖在标签左侧的紧凑编号角标（+1..+8，总数 ≥9 时末位为 +9，与 matchTabShortcut 一致） */
export function tabShortcutBadge(idx: number, total: number): string {
  if (idx < 0 || total <= 0 || idx >= total) return '';
  if (idx < 8) return `+${idx + 1}`;
  if (idx === total - 1 && total >= 9) return '+9';
  return '';
}

/** 判断事件目标或当前焦点是否处于文本编辑控件内（避免 macOS 输入框 Option+方向键跳词误亮顶栏标签角标） */
export function isEditableElement(target: EventTarget | null): boolean {
  if (!target || typeof target !== 'object') return false;
  const el = target as { tagName?: string; isContentEditable?: boolean; closest?: (sel: string) => Element | null };
  const tag: string = (el.tagName ?? '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (el.isContentEditable) return true;
  return !!el.closest?.('[contenteditable="true"], [contenteditable=""], [role="textbox"]');
}

const MODAL_OVERLAY_SELECTOR = '[role="dialog"], [role="alertdialog"], [aria-modal="true"], [role="menu"], [data-radix-popper-content-wrapper], .sp-more-pop, .lb';
const ACTIVE_MODAL_SELECTOR = '[aria-modal="true"]';
const HIDDEN_OVERLAY_SELECTOR = '.kp-off, [inert], [aria-hidden="true"], [hidden], [data-state="closed"], [data-closed], [data-ending-style]';

type RectLike = { width: number; height: number };

type OverlayNodeLike = {
  nodeType?: number;
  closest?: (sel: string) => Element | null;
  hidden?: boolean;
  inert?: boolean;
  getAttribute?: (name: string) => string | null;
  style?: { display?: string; visibility?: string };
  ownerDocument?: { defaultView?: { getComputedStyle?: (el: Element) => CSSStyleDeclaration } | null } | null;
  checkVisibility?: (opts?: { checkOpacity?: boolean; checkVisibilityCSS?: boolean }) => boolean;
  getClientRects?: () => { length: number };
  getBoundingClientRect?: () => RectLike;
  children?: ArrayLike<OverlayNodeLike>;
};

function hasVisibleChildRect(node: OverlayNodeLike): boolean {
  const kids: ArrayLike<OverlayNodeLike> | undefined = node.children;
  if (!kids || kids.length === 0) return false;
  for (let i = 0; i < kids.length; i += 1) {
    const child: OverlayNodeLike = kids[i];
    if (typeof child.getBoundingClientRect === 'function') {
      const r: RectLike = child.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) return true;
    }
    if (hasVisibleChildRect(child)) return true;
  }
  return false;
}

function isHiddenOverlayNode(node: OverlayNodeLike | null | undefined): boolean {
  if (!node || typeof node !== 'object') return false;
  if (node.hidden === true || node.inert === true) return true;
  if (
    node.getAttribute?.('aria-hidden') === 'true'
    || node.getAttribute?.('inert') != null
    || node.getAttribute?.('data-state') === 'closed'
    || node.getAttribute?.('data-closed') != null
    || node.getAttribute?.('data-ending-style') != null
  ) {
    return true;
  }
  if (
    node.style?.display === 'none'
    || node.style?.visibility === 'hidden'
    || node.style?.visibility === 'collapse'
  ) {
    return true;
  }
  if (node.closest?.(HIDDEN_OVERLAY_SELECTOR)) return true;

  // 真实 DOM 元素再核对计算样式、祖先隐藏与零尺寸渲染盒，防止 CSS 类隐藏的模态壳永久锁死快捷键
  if (node.nodeType === 1) {
    if (typeof node.checkVisibility === 'function' && node.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true }) === false) {
      return true;
    }
    const view = node.ownerDocument?.defaultView ?? (typeof window !== 'undefined' ? window : null);
    const cs: CSSStyleDeclaration | null = typeof view?.getComputedStyle === 'function'
      ? view.getComputedStyle(node as unknown as Element)
      : null;
    if (cs) {
      if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return true;
      if (parseFloat(cs.opacity) === 0 && cs.pointerEvents === 'none') return true;
      if (cs.display !== 'contents') {
        if (typeof node.getClientRects === 'function' && node.getClientRects().length === 0) return true;
        if (typeof node.getBoundingClientRect === 'function') {
          const rect: RectLike = node.getBoundingClientRect();
          if (rect.width <= 0 || rect.height <= 0) {
            const clipped: boolean = cs.overflow === 'hidden' || cs.overflow === 'clip' || cs.overflowX === 'hidden' || cs.overflowY === 'hidden';
            if (clipped || !hasVisibleChildRect(node)) return true;
          }
        }
      }
    }
  }
  return false;
}

/** 判断事件目标或焦点是否位于可见弹层/模态框内，或页面当前正打开可见模态对话框（排除保活隐藏页与 inert/aria-hidden 节点，避免锁死当前页快捷键） */
export function isInModalOverlay(
  target: EventTarget | null,
  doc?: (Pick<Document, 'querySelector'> & Partial<Pick<Document, 'querySelectorAll'>>) | null,
): boolean {
  if (target && typeof target === 'object') {
    const el = target as OverlayNodeLike;
    const hit: Element | null | undefined = el.closest?.(MODAL_OVERLAY_SELECTOR);
    if (hit && !isHiddenOverlayNode(el) && !isHiddenOverlayNode(hit as unknown as OverlayNodeLike)) {
      return true;
    }
  }
  if (doc) {
    if (typeof doc.querySelectorAll === 'function') {
      const nodes: Iterable<Element> = doc.querySelectorAll(ACTIVE_MODAL_SELECTOR);
      for (const node of nodes) {
        if (!isHiddenOverlayNode(node as unknown as OverlayNodeLike)) return true;
      }
      return false;
    }
    if (typeof doc.querySelector === 'function') {
      const hit: Element | null = doc.querySelector(ACTIVE_MODAL_SELECTOR);
      if (hit && !isHiddenOverlayNode(hit as unknown as OverlayNodeLike)) return true;
    }
  }
  return false;
}

/** 仅按住 Option（macOS）/ Alt（Win/Linux）且未在编辑输入、未在中文输入法组字、未叠加 Cmd/Ctrl/Shift 时显示标签编号角标 */
export function isTabHintTrigger(e: TabShortcutKeyEvent, editing = false): boolean {
  if (editing || isShortcutBlockedByIme(e)) return false;
  if (e.ctrlKey || e.metaKey || e.shiftKey) return false;
  return e.key === 'Alt' || e.altKey;
}

/**
 * 匹配顶部标签页快捷键（纯函数，防回归 scripts/scheme1.test.mjs）：
 * - Ctrl+Tab / Ctrl+Shift+Tab：前后循环切标签
 * - Cmd+1..9（macOS）：切第 1..8 个标签，9 跳到最后一个
 * - Option/Alt+1..9（按物理键 e.code）：切第 1..8 个标签，9 跳到最后一个
 * - Option/Alt+[ 与 ]（按物理键 BracketLeft / BracketRight）：切左右相邻标签
 * - Option/Alt+W（全平台）与 Control+W（仅 macOS，按物理键 KeyW）：关闭当前打开的工作标签
 * 输入法真实组词期间（isComposing）一律放行不拦截，中文输入法空闲态带物理键码的快捷键正常生效。
 */
export function matchTabShortcut(
  e: TabShortcutKeyEvent,
  tabs: readonly WorkTab[],
  activeId: string,
  mac: boolean,
  editing = false,
  inOverlay = false,
): TabShortcutAction | null {
  if (inOverlay || isShortcutBlockedByIme(e) || !tabs.length) return null;
  const code: string = e.code ?? '';
  const activeIdx: number = activeId ? tabs.findIndex((t: WorkTab) => tabId(t) === activeId) : -1;

  // 1. Ctrl+Tab / Ctrl+Shift+Tab：前后循环切换标签
  if (e.ctrlKey && !e.altKey && !e.metaKey && (code === 'Tab' || e.key === 'Tab')) {
    if (tabs.length < 2 && activeIdx >= 0) return null;
    const step: number = e.shiftKey ? -1 : 1;
    const nextIdx: number = activeIdx < 0
      ? (step > 0 ? 0 : tabs.length - 1)
      : (activeIdx + step + tabs.length) % tabs.length;
    return { type: 'switch', tab: tabs[nextIdx] };
  }

  // 2. macOS Cmd+1..9（非组词）：9 跳最后一个标签
  if (mac && e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey) {
    const n: number | null = digitFromEvent(e);
    if (n !== null) {
      const target: WorkTab | undefined = n === 9 ? tabs[tabs.length - 1] : tabs[n - 1];
      return target ? { type: 'switch', tab: target } : null;
    }
  }

  // 3. Option/Alt+W（全平台）与 Control+W（仅 macOS，非 macOS 放行给浏览器原生关标签）：
  // 非组字态下无论焦点是否在输入框都直接关闭当前工作标签，避免在输入框里敲出 ∑
  const isAltCloseMod: boolean = e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey;
  const isMacCtrlCloseMod: boolean = mac && e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey;
  if (isAltCloseMod || isMacCtrlCloseMod) {
    const isCloseKey: boolean = code === 'KeyW'
      || (!code && (e.key === 'w' || e.key === 'W' || (isAltCloseMod && e.key === '∑') || (isMacCtrlCloseMod && e.key === '\u0017')));
    if (isCloseKey) {
      return activeIdx >= 0 ? { type: 'close', tab: tabs[activeIdx] } : null;
    }
  }

  // 4. 其余 Option/Alt 组合（输入框聚焦时一律豁免，避免抢占 macOS 输入符号和跳词）
  if (!editing && e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
    const n: number | null = digitFromEvent(e);
    if (n !== null) {
      const target: WorkTab | undefined = n === 9 ? tabs[tabs.length - 1] : tabs[n - 1];
      return target ? { type: 'switch', tab: target } : null;
    }
    if (code === 'BracketLeft' || code === 'BracketRight') {
      if (tabs.length < 2 && activeIdx >= 0) return null;
      const step: number = code === 'BracketLeft' ? -1 : 1;
      const nextIdx: number = activeIdx < 0
        ? (step > 0 ? 0 : tabs.length - 1)
        : (activeIdx + step + tabs.length) % tabs.length;
      return { type: 'switch', tab: tabs[nextIdx] };
    }
  }

  return null;
}

/** 悬停 title 上的快捷键提示（macOS 显示 ⌥1 / ⌥9，其他平台显示 Alt+1 / Alt+9） */
export function tabShortcutHint(idx: number, total: number, mac: boolean): string {
  const mod: string = mac ? '⌥' : 'Alt+';
  if (idx < 8) return `（${mod}${idx + 1}）`;
  if (idx === total - 1) return `（${mod}9）`;
  return '';
}

export interface PreviewScrollTracker {
  /** 记录用户主动滚动输入（滚轮、触摸、翻页/方向键）及其当前基准位置 */
  markUserInput: (now: number, host?: object | null, scrollTop?: number) => void;
  /** 收到 scroll 事件时判定是否应把当前预览签转为常驻签；程序自动贴底/恢复滚动仅刷新基准，不误转正 */
  onScroll: (target: object, scrollTop: number, now: number) => boolean;
  /** 切路由后清空基准与输入窗口 */
  reset: () => void;
}

/**
 * 临时预览签滚动转正判定器：
 * 只有近期存在用户主动输入（userWindowMs 内）且滚动位移超过 thresholdPx 时才返回 true；
 * 晚于 250ms 发生的自动贴底、续载撑高或滚动位置恢复（无用户输入）只更新该滚动容器基准，绝不误把预览签转正。
 */
export function createPreviewScrollTracker(thresholdPx = 40, userWindowMs = 800): PreviewScrollTracker {
  let lastUserInputAt = -Infinity;
  let origins = new WeakMap<object, number>();
  return {
    markUserInput(now: number, host?: object | null, scrollTop?: number): void {
      lastUserInputAt = now;
      if (host && scrollTop !== undefined && !origins.has(host)) {
        origins.set(host, scrollTop);
      }
    },
    onScroll(target: object, scrollTop: number, now: number): boolean {
      if (now - lastUserInputAt > userWindowMs) {
        origins.set(target, scrollTop);
        return false;
      }
      const base: number | undefined = origins.get(target);
      if (base === undefined) {
        origins.set(target, scrollTop);
        return false;
      }
      return Math.abs(scrollTop - base) > thresholdPx;
    },
    reset(): void {
      lastUserInputAt = -Infinity;
      origins = new WeakMap<object, number>();
    },
  };
}
