/**
 * 桌面端窗格分组（VS Code 式 Editor Groups）状态机与纯函数。
 *
 * - 布局是一棵最多 4 个叶子的二叉树：叶子是一个窗格分组，自带一列标签和当前标签；分叉记方向（row 左右、col 上下）与比例。
 * - 一张标签只属于一个分组：保活池里同一页只有一份 DOM，不能同时出现在两格。看板本身也是一张真实标签，
 *   全站同一时刻只在一格出现；单窗格仅剩看板时留在看板，不留空窗格。
 * - 关掉某组最后一张标签，这片叶子从树上剪掉、兄弟撑满；全站关光回看板。
 * - 只剩 1 张标签的分组不能把这张标签拆到自己旁边：不出空格，拖到自己边缘也不给落位预览。
 * - 新窗格只由用户拖进来的、⌥ 点开的或主动拆出的标签产生，不按模板硬切，也不从别处挑页面往空格里塞。
 * - 状态按浏览器标签页存 sessionStorage，同时写一份 localStorage 给新开的浏览器标签页当起点；首次读到旧版 v1 标签与分屏时无损升级。
 */
import { useSyncExternalStore } from 'react';
import {
  addTab,
  BOARD_TAB_ID,
  cleanTabTitle,
  isEvictionProtected,
  isSettingsPath,
  isShortcutBlockedByIme,
  isTabValid,
  makeWorkTab,
  MAX_WORK_TABS,
  normalizePinnedOrder,
  openPermanentTab,
  openPreviewTab,
  parseStoredTabs,
  parseTabList,
  parseWorkRoute,
  patchTab,
  pruneLastWorkPath,
  rememberWorkPath,
  reorderTabs,
  tabId,
  tabPath,
  WORK_TABS_KEY,
  type BrowserControlMode,
  type BrowserTabMeta,
  type TabRoute,
  type WorkTab,
} from './workTabs';
import { appRoutePath, parseAppItemKey, parseAppRoute } from './workbenchApps';
import { docRoutePath, parseDocKey, parseDocRoute } from './docRoute';

export type SplitDir = 'row' | 'col';
export type PaneCorner = 'bottom-right' | 'other';
export type DropZone = 'left' | 'right' | 'top' | 'bottom' | 'center';
export type EdgeZone = Exclude<DropZone, 'center'>;
export type FocusDir = 'left' | 'right' | 'up' | 'down';

export type PaneTarget =
  | { kind: 'board' }
  | { kind: 'butler'; search?: string; hash?: string }
  | { kind: 'activity'; search?: string; hash?: string }
  | { kind: 'topic'; key: string; search?: string; hash?: string }
  | { kind: 'project'; key: string; sub?: string; search?: string; hash?: string }
  | { kind: 'app'; key: string; search?: string; hash?: string }
  | { kind: 'doc'; key: string; search?: string; hash?: string }
  | { kind: 'new'; search?: string; hash?: string }
  | { kind: 'browser'; key: string; url: string; controlMode: BrowserControlMode; boundTopicKey?: string; search?: string; hash?: string };

/** 一个窗格分组：自带一列标签；activeTabId 为 BOARD_TAB_ID 时这一格在看看板 */
export interface PaneLeaf {
  type: 'leaf';
  id: string;
  tabs: WorkTab[];
  activeTabId: string;
}

/** 一次劈分：row 为左右并排（a 在左），col 为上下叠放（a 在上）；ratio 是 a 占的份额 */
export interface PaneSplit {
  type: 'split';
  id: string;
  dir: SplitDir;
  ratio: number;
  a: PaneNode;
  b: PaneNode;
}

export type PaneNode = PaneLeaf | PaneSplit;

export interface PaneLayoutStateV2 {
  version: 2;
  root: PaneNode;
  focusedGroupId: string;
  maximizedGroupId: string | null;
  flashGroupId: string | null;
  flashSeq: number;
  /** 单调递增的下一次新窗格编号（仅在有高编号窗格合拢后保留，避免新窗格复用旧编号撞上关闭历史栈） */
  nextGroupNum?: number;
}

/** 一个可见分组此刻在看什么（由分组的当前标签推出来，供路由、窗格头和保活槽位用） */
export interface PaneSlot {
  id: string;
  target: PaneTarget;
}

/** 拖放落下去会发生什么：劈出新分组，或并进目标分组 */
export type DropPlan = { kind: 'split'; zone: EdgeZone } | { kind: 'into' };

export interface SplitShortcutKeyEvent {
  key: string;
  code?: string;
  keyCode?: number;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  isComposing?: boolean;
}

export type SplitShortcutAction =
  | { type: 'split-right' }
  | { type: 'focus-dir'; dir: FocusDir }
  | { type: 'toggle-maximize' }
  | { type: 'close-group' };

export const PANE_LAYOUT_KEY = 'covey.paneLayout.v2';
/** 旧版按浏览器标签页存的分屏模板（只读来迁移） */
export const SPLIT_SESSION_V1_KEY = 'covey.splitSession.v1';
export { BOARD_TAB_ID, MAX_WORK_TABS };
export const BOARD_TAB: WorkTab = { type: 'board', key: 'board' };
export const MAX_PANE_GROUPS = 4;
export const MIN_PANE_W = 360;
export const MIN_PANE_H = 300;
export const MIN_SPLIT_VIEWPORT_W = 880;
export const AUTO_MINI_SIDE_MAX_W = 1199;
export const RATIO_MIN = 0.3;
export const RATIO_MAX = 0.7;
export const DROP_EDGE_FRAC = 0.28;

/* ---------- 目标与路径 ---------- */

function normalizeSearch(raw: string): string {
  if (!raw || raw === '?') return '';
  return raw.startsWith('?') ? raw : `?${raw}`;
}

function normalizeHash(raw: string): string {
  if (!raw || raw === '#') return '';
  return raw.startsWith('#') ? raw : `#${raw}`;
}

function decodeKey(raw: string): string | null {
  try {
    return decodeURIComponent(raw) || null;
  } catch {
    return null;
  }
}

/** 把路径解析成可分屏的目标对象（完整保留查询参数与锚点）；设置页、搜索页等非工作区目标返回 null。
 *  内置网页的地址不在路径里：从路径只认出是哪一页网页会话，网址和由谁操作记在标签上。 */
export function parsePaneTarget(pathname: string, search = '', hash = ''): PaneTarget | null {
  const cleanPath: string = pathname.split(/[?#]/u)[0] || '/';
  const inlineSearch: string = pathname.includes('?') ? `?${pathname.split('?')[1].split('#')[0]}` : '';
  const inlineHash: string = pathname.includes('#') ? `#${pathname.split('#').slice(1).join('#')}` : '';
  const rawSearch: string = normalizeSearch(search || inlineSearch);
  const rawHash: string = normalizeHash(hash || inlineHash);
  const extras: { search?: string; hash?: string } = {
    ...(rawSearch ? { search: rawSearch } : {}),
    ...(rawHash ? { hash: rawHash } : {}),
  };
  if (cleanPath === '/') return { kind: 'board' };
  if (cleanPath === '/butler') return { kind: 'butler', ...extras };
  if (cleanPath === '/activity') return { kind: 'activity', ...extras };
  if (cleanPath === '/new') return { kind: 'new', ...extras };
  const am = parseAppRoute(cleanPath);
  if (am) return { kind: 'app', key: am.key, ...extras };
  const dm = parseDocRoute(cleanPath);
  if (dm) return { kind: 'doc', key: dm.key, ...extras };
  const bm: RegExpMatchArray | null = /^\/browser\/([^/]+)$/u.exec(cleanPath);
  if (bm) {
    const key: string | null = decodeKey(bm[1]);
    return key ? { kind: 'browser', key, url: '', controlMode: 'human', ...extras } : null;
  }
  const tm: RegExpMatchArray | null = /^\/topics\/([^/]+)$/u.exec(cleanPath);
  if (tm) {
    const key: string | null = decodeKey(tm[1]);
    return key ? { kind: 'topic', key, ...extras } : null;
  }
  const pm: RegExpMatchArray | null = /^\/projects\/([^/]+)(\/.*)?$/u.exec(cleanPath);
  if (pm) {
    const key: string | null = decodeKey(pm[1]);
    if (!key) return null;
    const sub: string = pm[2] && pm[2] !== '/' ? pm[2] : '';
    return sub ? { kind: 'project', key, sub, ...extras } : { kind: 'project', key, ...extras };
  }
  return null;
}

export function paneTargetPath(target: PaneTarget): string {
  return `${paneTargetPathname(target)}${paneTargetSearch(target)}${paneTargetHash(target)}`;
}

export function paneTargetPathname(target: PaneTarget): string {
  switch (target.kind) {
    case 'board': return '/';
    case 'butler': return '/butler';
    case 'activity': return '/activity';
    case 'new': return '/new';
    case 'topic': return `/topics/${encodeURIComponent(target.key)}`;
    case 'project': return `/projects/${encodeURIComponent(target.key)}${target.sub ?? ''}`;
    case 'app': {
      const parsed = parseAppItemKey(target.key);
      return parsed ? appRoutePath(parsed.pluginId, parsed.entryId) : `/apps/${target.key}`;
    }
    case 'doc': return docRoutePath(target.key);
    case 'browser': return `/browser/${encodeURIComponent(target.key)}`;
  }
}

export function paneTargetSearch(target: PaneTarget): string {
  return target.kind === 'board' ? '' : (target.search ?? '');
}

export function paneTargetHash(target: PaneTarget): string {
  return target.kind === 'board' ? '' : (target.hash ?? '');
}

/** 计算单个窗格的隔离路由位置：仅当该窗格正聚焦且顶层路由 pathname、search 与目标锚点都一致时才复用顶层 Location，
 *  避免切焦或点击标签时的 1 帧过渡期把另一页路由错传进当前窗格组件。 */
export function resolvePaneLocation<L extends { pathname: string; search: string; hash: string; state: unknown; key: string }>(
  pane: PaneSlot,
  focusedPaneId: string,
  topLocation: L,
  cache: Map<string, L>,
): L {
  const pathname: string = paneTargetPathname(pane.target);
  const search: string = paneTargetSearch(pane.target);
  const hash: string = paneTargetHash(pane.target);
  if (
    pane.id === focusedPaneId
    && topLocation.pathname === pathname
    && topLocation.search === search
    && (!hash || topLocation.hash === hash)
  ) {
    return topLocation;
  }
  const cacheKey: string = `${pane.id}|${pathname}${search}${hash}`;
  const cached: L | undefined = cache.get(cacheKey);
  if (cached) return cached;
  const created = { pathname, search, hash, state: null, key: `sp-${pane.id}-${pathname}${search}${hash}` } as L;
  if (cache.size > 64) cache.clear();
  cache.set(cacheKey, created);
  return created;
}

/** 目标的规范身份标识（与 WorkTab 的 tabId 对齐，看板为 'board'） */
export function paneTargetId(target: PaneTarget): string {
  switch (target.kind) {
    case 'board': return BOARD_TAB_ID;
    case 'butler': return 'butler:butler';
    case 'activity': return 'activity:activity';
    case 'new': return 'new:new';
    case 'topic': return `topic:${target.key}`;
    case 'project': return `project:${target.key}`;
    case 'app': return `app:${target.key}`;
    case 'doc': return `doc:${target.key}`;
    case 'browser': return `browser:${target.key}`;
  }
}

/** 对应到 KeepAlivePool 静态或动态保活槽位的 key */
export function paneSlotKey(target: PaneTarget): string {
  switch (target.kind) {
    case 'board': return '/';
    case 'butler': return '/butler';
    case 'activity': return '/activity';
    case 'new': return 'dyn:new:new';
    case 'topic': return `dyn:topic:${target.key}`;
    case 'project': return `dyn:project:${target.key}`;
    case 'app': return `dyn:app:${target.key}`;
    case 'doc': return `dyn:doc:${target.key}`;
    case 'browser': return `dyn:browser:${target.key}`;
  }
}

/** 标签 → 它此刻停留的目标（带上专项子视图、查询参数、锚点与内置网页信息） */
export function workTabToTarget(tab: WorkTab): PaneTarget {
  const extras: { search?: string; hash?: string } = {
    ...(tab.route?.search ? { search: tab.route.search } : {}),
    ...(tab.route?.hash ? { hash: tab.route.hash } : {}),
  };
  switch (tab.type) {
    case 'board': return { kind: 'board' };
    case 'butler': return { kind: 'butler', ...extras };
    case 'activity': return { kind: 'activity', ...extras };
    case 'new': return { kind: 'new', ...extras };
    case 'project': return tab.route?.sub ? { kind: 'project', key: tab.key, sub: tab.route.sub, ...extras } : { kind: 'project', key: tab.key, ...extras };
    case 'app': return { kind: 'app', key: tab.key, ...extras };
    case 'doc': return { kind: 'doc', key: tab.key, ...extras };
    case 'browser': return {
      kind: 'browser',
      key: tab.key,
      url: tab.browser?.url ?? '',
      controlMode: tab.browser?.controlMode ?? 'human',
      ...(tab.browser?.boundTopicKey ? { boundTopicKey: tab.browser.boundTopicKey } : {}),
      ...extras,
    };
    case 'topic': return { kind: 'topic', key: tab.key, ...extras };
  }
}

/** 目标 → 标签（含看板）；停留位置随目标带上 */
export function targetToWorkTab(target: PaneTarget): WorkTab | null {
  if (target.kind === 'board') return makeWorkTab('board', 'board');
  const route: TabRoute = {
    ...(target.kind === 'project' && target.sub ? { sub: target.sub } : {}),
    ...(target.search ? { search: target.search } : {}),
    ...(target.hash ? { hash: target.hash } : {}),
  };
  switch (target.kind) {
    case 'butler': return makeWorkTab('butler', 'butler', { route });
    case 'activity': return makeWorkTab('activity', 'activity', { route });
    case 'new': return makeWorkTab('new', 'new', { route });
    case 'browser': {
      const browser: BrowserTabMeta = {
        url: target.url,
        controlMode: target.controlMode,
        ...(target.boundTopicKey ? { boundTopicKey: target.boundTopicKey } : {}),
      };
      return makeWorkTab('browser', target.key, { route, browser });
    }
    default: return makeWorkTab(target.kind, target.key, { route });
  }
}

/** 夹紧单轴分割比例：同时满足 30%–70% 与最小窗格像素（横向 >=360px、纵向 >=300px） */
export function clampSplitRatio(ratio: number, totalPx: number, minPx: number = MIN_PANE_W): number {
  const safe: number = Number.isFinite(ratio) ? ratio : 0.5;
  const minFrac: number = totalPx > 0 ? Math.min(0.5, minPx / totalPx) : RATIO_MIN;
  const lo: number = Math.max(RATIO_MIN, minFrac);
  const hi: number = Math.min(RATIO_MAX, 1 - minFrac);
  if (lo >= hi) return 0.5;
  return Math.max(lo, Math.min(hi, safe));
}

const clampRatio = (r: number): number => (Number.isFinite(r) ? Math.max(RATIO_MIN, Math.min(RATIO_MAX, r)) : 0.5);

/** 识别指针落在目标窗格的 28% 四周边缘停靠区还是中央替换区 */
export function resolveDropZone(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number },
): DropZone {
  if (rect.width <= 0 || rect.height <= 0) return 'center';
  const rx: number = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  const ry: number = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
  const minEdge: number = Math.min(rx, 1 - rx, ry, 1 - ry);
  if (minEdge > DROP_EDGE_FRAC) return 'center';
  if (minEdge === rx) return 'left';
  if (minEdge === 1 - rx) return 'right';
  if (minEdge === ry) return 'top';
  return 'bottom';
}

/* ---------- 树的读法 ---------- */

/** 全部叶子，按阅读顺序（先 a 后 b：左到右、上到下） */
export function leavesOf(root: PaneNode): PaneLeaf[] {
  const out: PaneLeaf[] = [];
  const walk = (n: PaneNode): void => {
    if (n.type === 'leaf') {
      out.push(n);
      return;
    }
    walk(n.a);
    walk(n.b);
  };
  walk(root);
  return out;
}

export function findLeaf(root: PaneNode, id: string): PaneLeaf | undefined {
  return leavesOf(root).find((l: PaneLeaf) => l.id === id);
}

export function findGroupOfTab(state: PaneLayoutStateV2, id: string): PaneLeaf | undefined {
  return leavesOf(state.root).find(
    (l: PaneLeaf) => l.tabs.some((t: WorkTab) => tabId(t) === id) || (id === BOARD_TAB_ID && l.activeTabId === BOARD_TAB_ID),
  );
}

/** 全部分组的标签按阅读顺序摊平（旧的全局顶栏和「已打开」判断用） */
export function allTabsOf(state: PaneLayoutStateV2): WorkTab[] {
  return leavesOf(state.root).flatMap((l: PaneLeaf) => l.tabs);
}

export function focusedLeafOf(state: PaneLayoutStateV2): PaneLeaf {
  const leaves: PaneLeaf[] = leavesOf(state.root);
  return leaves.find((l: PaneLeaf) => l.id === state.focusedGroupId) ?? leaves[0];
}

export function activeTabOf(leaf: PaneLeaf): WorkTab | null {
  return leaf.tabs.find((t: WorkTab) => tabId(t) === leaf.activeTabId) ?? null;
}

/** 分组此刻在看的目标：当前标签，没有就是看板 */
export function leafTargetOf(leaf: PaneLeaf): PaneTarget {
  const tab: WorkTab | null = activeTabOf(leaf);
  return tab ? workTabToTarget(tab) : { kind: 'board' };
}

function firstLeaf(n: PaneNode): PaneLeaf {
  return n.type === 'leaf' ? n : firstLeaf(n.a);
}

function lastLeaf(n: PaneNode): PaneLeaf {
  return n.type === 'leaf' ? n : lastLeaf(n.b);
}

function nodeIds(n: PaneNode, out: Set<string> = new Set<string>()): Set<string> {
  out.add(n.id);
  if (n.type === 'split') {
    nodeIds(n.a, out);
    nodeIds(n.b, out);
  }
  return out;
}

function leafNum(id: string): number {
  const m: RegExpMatchArray | null = /^g(\d+)$/u.exec(id);
  return m ? Number(m[1]) : 0;
}

function maxLeafNum(...roots: PaneNode[]): number {
  let max = 0;
  for (const r of roots) {
    for (const l of leavesOf(r)) {
      const n: number = leafNum(l.id);
      if (n > max) max = n;
    }
  }
  return max;
}

/** 取一个新分割节点 id：避开前后两棵树里出现过的 */
function freshId(prefix: 'g' | 's', ...roots: PaneNode[]): string {
  const used = new Set<string>();
  for (const r of roots) nodeIds(r, used);
  for (let n = 1; ; n += 1) {
    const id: string = `${prefix}${n}`;
    if (!used.has(id)) return id;
  }
}

/** 为新劈出的窗格分配永不复用的单调编号 gN，避免已合拢窗格的编号被新分屏撞用 */
function freshGroupId(state: PaneLayoutStateV2, ...roots: PaneNode[]): string {
  const used = new Set<string>();
  nodeIds(state.root, used);
  for (const r of roots) nodeIds(r, used);
  let n: number = Math.max(state.nextGroupNum ?? 1, maxLeafNum(state.root, ...roots) + 1);
  while (used.has(`g${n}`)) n += 1;
  return `g${n}`;
}

function replaceLeaf(n: PaneNode, id: string, next: PaneLeaf): PaneNode {
  if (n.type === 'leaf') return n.id === id ? next : n;
  const a: PaneNode = replaceLeaf(n.a, id, next);
  const b: PaneNode = replaceLeaf(n.b, id, next);
  return a === n.a && b === n.b ? n : { ...n, a, b };
}

function replaceSplit(n: PaneNode, id: string, fn: (s: PaneSplit) => PaneSplit): PaneNode {
  if (n.type === 'leaf') return n;
  if (n.id === id) return fn(n);
  const a: PaneNode = replaceSplit(n.a, id, fn);
  const b: PaneNode = replaceSplit(n.b, id, fn);
  return a === n.a && b === n.b ? n : { ...n, a, b };
}

/** 把一片叶子从树上剪掉，兄弟顶上它父节点的位置；heir 是几何上顶替它的那个分组（焦点落点） */
function removeLeaf(n: PaneNode, id: string): { node: PaneNode | null; heir: string | null } {
  if (n.type === 'leaf') return n.id === id ? { node: null, heir: null } : { node: n, heir: null };
  if (n.a.type === 'leaf' && n.a.id === id) return { node: n.b, heir: firstLeaf(n.b).id };
  if (n.b.type === 'leaf' && n.b.id === id) return { node: n.a, heir: lastLeaf(n.a).id };
  const ra = removeLeaf(n.a, id);
  if (ra.node !== n.a) return { node: ra.node ? { ...n, a: ra.node } : n.b, heir: ra.heir };
  const rb = removeLeaf(n.b, id);
  if (rb.node !== n.b) return { node: rb.node ? { ...n, b: rb.node } : n.a, heir: rb.heir };
  return { node: n, heir: null };
}

/** 在目标叶子的某条边上劈出新叶子 */
function splitLeafAt(n: PaneNode, targetId: string, zone: EdgeZone, fresh: PaneLeaf, splitId: string): PaneNode {
  if (n.type === 'leaf') {
    if (n.id !== targetId) return n;
    const dir: SplitDir = zone === 'top' || zone === 'bottom' ? 'col' : 'row';
    const before: boolean = zone === 'left' || zone === 'top';
    return { type: 'split', id: splitId, dir, ratio: 0.5, a: before ? fresh : n, b: before ? n : fresh };
  }
  const a: PaneNode = splitLeafAt(n.a, targetId, zone, fresh, splitId);
  const b: PaneNode = splitLeafAt(n.b, targetId, zone, fresh, splitId);
  return a === n.a && b === n.b ? n : { ...n, a, b };
}

/* ---------- 状态的收口 ---------- */

export function createInitialPaneLayout(first: WorkTab | null = null): PaneLayoutStateV2 {
  const seed: WorkTab = first
    ? makeWorkTab(first.type, first.key, {
        preview: first.preview,
        pinned: first.pinned,
        title: first.title,
        route: first.route,
        browser: first.browser,
      })
    : BOARD_TAB;
  return {
    version: 2,
    root: { type: 'leaf', id: 'g1', tabs: [seed], activeTabId: tabId(seed) },
    focusedGroupId: 'g1',
    maximizedGroupId: null,
    flashGroupId: null,
    flashSeq: 0,
  };
}

interface Settle {
  focusedGroupId?: string;
  maximizedGroupId?: string | null;
  flashGroupId?: string | null;
  flashSeq?: number;
}

/** 换上新树后把焦点、最大化与轻闪收口到仍存在的分组；什么都没变时返回原引用（订阅方据此跳过重画） */
function settle(state: PaneLayoutStateV2, root: PaneNode, patch: Settle = {}): PaneLayoutStateV2 {
  const leaves: PaneLeaf[] = leavesOf(root);
  const has = (id: string | null | undefined): boolean => Boolean(id) && leaves.some((l: PaneLeaf) => l.id === id);
  const wantFocus: string = patch.focusedGroupId ?? state.focusedGroupId;
  const focusedGroupId: string = has(wantFocus) ? wantFocus : leaves[0].id;
  const wantMax: string | null = patch.maximizedGroupId !== undefined ? patch.maximizedGroupId : state.maximizedGroupId;
  const maximizedGroupId: string | null = leaves.length > 1 && has(wantMax) ? wantMax : null;
  const wantFlash: string | null = patch.flashGroupId !== undefined ? patch.flashGroupId : state.flashGroupId;
  const flashGroupId: string | null = has(wantFlash) ? wantFlash : null;
  const flashSeq: number = patch.flashSeq ?? state.flashSeq;
  const prevFloor: number = Math.max(state.nextGroupNum ?? 1, maxLeafNum(state.root) + 1);
  const curFloor: number = maxLeafNum(root) + 1;
  const nextGroupNum: number | undefined = prevFloor > curFloor ? prevFloor : undefined;
  if (
    root === state.root
    && focusedGroupId === state.focusedGroupId
    && maximizedGroupId === state.maximizedGroupId
    && flashGroupId === state.flashGroupId
    && flashSeq === state.flashSeq
    && nextGroupNum === state.nextGroupNum
  ) {
    return state;
  }
  return {
    version: 2,
    root,
    focusedGroupId,
    maximizedGroupId,
    flashGroupId,
    flashSeq,
    ...(nextGroupNum ? { nextGroupNum } : {}),
  };
}

/** 切焦到某分组；它之外的分组正最大化时顺带还原，好让人看到目标 */
function focusOn(state: PaneLayoutStateV2, id: string): Settle {
  return {
    focusedGroupId: id,
    maximizedGroupId: state.maximizedGroupId && state.maximizedGroupId !== id ? null : state.maximizedGroupId,
  };
}

function flashOn(state: PaneLayoutStateV2, id: string): Settle {
  return { flashGroupId: id, flashSeq: state.flashSeq + 1 };
}

/** 从分组里拿走一张标签：当前标签被拿走时先切右邻、再左邻；emptied 表示拿空了（多分组剪掉、单分组回看板） */
function takeTab(leaf: PaneLeaf, id: string): { leaf: PaneLeaf; emptied: boolean } {
  const idx: number = leaf.tabs.findIndex((t: WorkTab) => tabId(t) === id);
  if (idx < 0) return { leaf, emptied: false };
  const tabs: WorkTab[] = leaf.tabs.filter((_t: WorkTab, i: number) => i !== idx);
  const wasActive: boolean = leaf.activeTabId === id;
  if (tabs.length === 0) {
    return {
      leaf: { ...leaf, tabs: [BOARD_TAB], activeTabId: BOARD_TAB_ID },
      emptied: wasActive,
    };
  }
  const activeTabId: string = !wasActive
    ? leaf.activeTabId
    : tabId(tabs[Math.min(idx, tabs.length - 1)]);
  return { leaf: { ...leaf, tabs, activeTabId }, emptied: false };
}

/** 剪掉一个分组：焦点在它身上时落到顶替它位置的相邻分组 */
function pruneLeaf(state: PaneLayoutStateV2, root: PaneNode, id: string, patch: Settle = {}): PaneLayoutStateV2 {
  const { node, heir } = removeLeaf(root, id);
  if (!node) return settle(state, root, patch);
  const focus: string = patch.focusedGroupId ?? state.focusedGroupId;
  return settle(state, node, { ...patch, focusedGroupId: focus === id && heir ? heir : focus });
}

/**
 * 单个分组超出 12 张上限时的挤签规则：
 * - 跳过锁定签、看板签、「请你接手」网页签以及必保标签 mustKeepIds；
 * - 优先保留 preferKeepId（如刚离开的当前激活签），实在没有其他未受保护标签时再替换它；
 * - 若既有 12 张全部受保护，返回 blocked: true，绝不悄悄删掉受保护标签。
 */
function tryCapTabs(
  tabs: readonly WorkTab[],
  mustKeepIds: readonly string[],
  preferKeepId?: string,
): { tabs: WorkTab[] | null; blocked: boolean } {
  const next: WorkTab[] = normalizePinnedOrder([...tabs]);
  const mustKeep = new Set<string>(mustKeepIds);
  while (next.length > MAX_WORK_TABS) {
    let drop: number = next.findIndex(
      (t: WorkTab) => !isEvictionProtected(t) && !t.preview && !mustKeep.has(tabId(t)) && tabId(t) !== preferKeepId,
    );
    if (drop < 0) {
      drop = next.findIndex(
        (t: WorkTab) => !isEvictionProtected(t) && !mustKeep.has(tabId(t)) && tabId(t) !== preferKeepId,
      );
    }
    if (drop < 0 && preferKeepId && !mustKeep.has(preferKeepId)) {
      drop = next.findIndex((t: WorkTab) => !isEvictionProtected(t) && !mustKeep.has(tabId(t)));
    }
    if (drop < 0) return { tabs: null, blocked: true };
    next.splice(drop, 1);
  }
  return { tabs: next, blocked: false };
}

/** 仅用于旧存档解析/迁移：超上限且全受保护时保住 keepId 并裁去末尾多余项 */
function capTabsForMigration(tabs: readonly WorkTab[], keepId: string): WorkTab[] {
  const capped = tryCapTabs(tabs, [keepId]);
  if (capped.tabs) return capped.tabs;
  const next: WorkTab[] = normalizePinnedOrder([...tabs]);
  while (next.length > MAX_WORK_TABS) {
    let drop: number = next.length - 1;
    while (drop >= 0 && tabId(next[drop]) === keepId) drop -= 1;
    if (drop < 0) break;
    next.splice(drop, 1);
  }
  return next;
}

function canAcceptNewTabInGroup(leaf: PaneLeaf, incomingId: string): boolean {
  if (leaf.tabs.length < MAX_WORK_TABS) return true;
  if (leaf.tabs.some((t: WorkTab) => tabId(t) === incomingId)) return true;
  return leaf.tabs.some((t: WorkTab) => !isEvictionProtected(t));
}

/* ---------- 可见分组、几何与水印角 ---------- */

/** 当前生效（可见）的分组：窄屏软退只露聚焦那一格，临时最大化只露最大化那一格 */
export function visibleGroupsOf(state: PaneLayoutStateV2, viewportWidth = 1440): PaneLeaf[] {
  if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) return [focusedLeafOf(state)];
  const leaves: PaneLeaf[] = leavesOf(state.root);
  if (state.maximizedGroupId) {
    const max: PaneLeaf | undefined = leaves.find((l: PaneLeaf) => l.id === state.maximizedGroupId);
    if (max) return [max];
  }
  return leaves;
}

/** 可见分组各自在看的目标（旧窗格头、侧栏「在屏」判断与笔记栏用） */
export function visiblePanesOf(state: PaneLayoutStateV2, viewportWidth = 1440): PaneSlot[] {
  return visibleGroupsOf(state, viewportWidth).map((l: PaneLeaf) => ({ id: l.id, target: leafTargetOf(l) }));
}

export function focusedPaneOf(state: PaneLayoutStateV2): PaneSlot {
  const leaf: PaneLeaf = focusedLeafOf(state);
  return { id: leaf.id, target: leafTargetOf(leaf) };
}

/** 舞台此刻怎么摆：单屏（含窄屏软退）、并排，或临时最大化一格 */
export function paneViewOf(state: PaneLayoutStateV2, viewportWidth = 1440): 'single' | 'split' | 'maximized' {
  if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) return 'single';
  if (leavesOf(state.root).length <= 1) return 'single';
  return state.maximizedGroupId ? 'maximized' : 'split';
}

/** 树根的劈分方向（只有两格并排时就是这两格的摆法；一格时按左右算），笔记栏据此判断两格是左右还是上下 */
export function rootSplitDirOf(root: PaneNode): SplitDir {
  return root.type === 'split' ? root.dir : 'row';
}

/** 在 1024px 档桌面（880..1199px）进入分屏时自动把侧栏收成 52px 图标轨 */
export function shouldAutoMiniSideForSplit(state: PaneLayoutStateV2, viewportWidth: number): boolean {
  if (viewportWidth < MIN_SPLIT_VIEWPORT_W || viewportWidth > AUTO_MINI_SIDE_MAX_W) return false;
  return paneViewOf(state, viewportWidth) === 'split';
}

export interface PaneRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** 分组在舞台上的绝对定位（类型别名而非接口：要能直接当 style 用） */
export type PaneBoxCss = {
  left: string;
  top: string;
  width: string;
  height: string;
};

export interface LeafGeometry {
  id: string;
  rect: PaneRect;
  css: PaneBoxCss;
}

export interface SashGeometry {
  /** 对应的劈分节点 id */
  id: string;
  dir: SplitDir;
  ratio: number;
  /** 这次劈分占的整块区域（拖动时按它换算比例） */
  box: PaneRect;
  /** 分割线的位置：row 是竖线（left/top/height），col 是横线（left/top/width） */
  css: { left: string; top: string; width?: string; height?: string };
}

export interface PaneGeometry {
  leaves: LeafGeometry[];
  sashes: SashGeometry[];
}

/** 劈分比例在舞台上的 CSS 自定义属性名：拖分割线时直接改它，浏览器自己重排，不经 React 重画 */
export const splitRatioVar = (id: string): string => `--sr-${id}`;

/** 一段坐标：数值（0..1）与等价的 CSS 表达式（引用各劈分比例变量） */
interface Term {
  n: number;
  c: string;
}

const ONE: Term = { n: 1, c: '1' };
const ZERO: Term = { n: 0, c: '0' };
const mul = (a: Term, b: Term): Term => (a.c === '1' ? b : b.c === '1' ? a : { n: a.n * b.n, c: `${a.c} * ${b.c}` });
const add = (a: Term, b: Term): Term => (a.c === '0' ? b : b.c === '0' ? a : { n: a.n + b.n, c: `(${a.c} + ${b.c})` });
const pct = (t: Term): string => (t.c === '0' ? '0%' : t.c === '1' ? '100%' : `calc(${t.c} * 100%)`);

/** 每个分组与每条分割线在舞台里的相对位置。数值给命中测试与方向切焦用，CSS 表达式给平铺定位用 */
export function paneGeometry(root: PaneNode): PaneGeometry {
  const leaves: LeafGeometry[] = [];
  const sashes: SashGeometry[] = [];
  const walk = (n: PaneNode, x: Term, y: Term, w: Term, h: Term): void => {
    if (n.type === 'leaf') {
      leaves.push({
        id: n.id,
        rect: { x: x.n, y: y.n, w: w.n, h: h.n },
        css: { left: pct(x), top: pct(y), width: pct(w), height: pct(h) },
      });
      return;
    }
    const v: string = `var(${splitRatioVar(n.id)}, ${n.ratio})`;
    const r: Term = { n: n.ratio, c: v };
    const inv: Term = { n: 1 - n.ratio, c: `(1 - ${v})` };
    const box: PaneRect = { x: x.n, y: y.n, w: w.n, h: h.n };
    if (n.dir === 'row') {
      const wa: Term = mul(w, r);
      const xb: Term = add(x, wa);
      sashes.push({ id: n.id, dir: 'row', ratio: n.ratio, box, css: { left: pct(xb), top: pct(y), height: pct(h) } });
      walk(n.a, x, y, wa, h);
      walk(n.b, xb, y, mul(w, inv), h);
      return;
    }
    const ha: Term = mul(h, r);
    const yb: Term = add(y, ha);
    sashes.push({ id: n.id, dir: 'col', ratio: n.ratio, box, css: { left: pct(x), top: pct(yb), width: pct(w) } });
    walk(n.a, x, y, w, ha);
    walk(n.b, x, yb, w, mul(h, inv));
  };
  walk(root, ZERO, ZERO, ONE, ONE);
  return { leaves, sashes };
}

/** 树里唯一贴着舞台右下角的叶子：一路走 b（右边、下边）到底 */
export function bottomRightGroupIdOf(root: PaneNode): string {
  return lastLeaf(root).id;
}

/** 托管态（妙搭）右下角水印只让唯一一格避让：窄屏看聚焦格，最大化看最大化那格，平常看树里最右最下的叶子 */
export function cornerOfGroup(state: PaneLayoutStateV2, groupId: string, viewportWidth = 1440): PaneCorner {
  const view = paneViewOf(state, viewportWidth);
  const corner: string = view === 'single'
    ? focusedLeafOf(state).id
    : view === 'maximized'
      ? (state.maximizedGroupId as string)
      : bottomRightGroupIdOf(state.root);
  return corner === groupId ? 'bottom-right' : 'other';
}

/** 从某分组出发按屏幕方向找相邻分组：只认那个方向上与它有交叠的分组，取最近的，并列时取中心最对齐的 */
export function neighborGroupId(root: PaneNode, fromId: string, dir: FocusDir): string | null {
  const rects: LeafGeometry[] = paneGeometry(root).leaves;
  const cur: LeafGeometry | undefined = rects.find((g: LeafGeometry) => g.id === fromId);
  if (!cur) return null;
  const eps = 1e-6;
  const c = cur.rect;
  let best: { id: string; gap: number; skew: number } | null = null;
  for (const g of rects) {
    if (g.id === fromId) continue;
    const r = g.rect;
    const horizontal: boolean = dir === 'left' || dir === 'right';
    const overlap: number = horizontal
      ? Math.min(c.y + c.h, r.y + r.h) - Math.max(c.y, r.y)
      : Math.min(c.x + c.w, r.x + r.w) - Math.max(c.x, r.x);
    if (overlap <= eps) continue;
    let gap: number;
    if (dir === 'right') gap = r.x - (c.x + c.w);
    else if (dir === 'left') gap = c.x - (r.x + r.w);
    else if (dir === 'down') gap = r.y - (c.y + c.h);
    else gap = c.y - (r.y + r.h);
    if (gap < -eps) continue;
    const skew: number = horizontal
      ? Math.abs((r.y + r.h / 2) - (c.y + c.h / 2))
      : Math.abs((r.x + r.w / 2) - (c.x + c.w / 2));
    if (!best || gap < best.gap - eps || (Math.abs(gap - best.gap) <= eps && skew < best.skew)) {
      best = { id: g.id, gap, skew };
    }
  }
  return best?.id ?? null;
}

/** ⌥ 点开时的「旁边那一格」：先右、再左、再下、再上，都没有就随便另一格 */
function besideGroupId(state: PaneLayoutStateV2): string | null {
  const from: string = focusedLeafOf(state).id;
  for (const dir of ['right', 'left', 'down', 'up'] as const) {
    const hit: string | null = neighborGroupId(state.root, from, dir);
    if (hit) return hit;
  }
  return leavesOf(state.root).find((l: PaneLeaf) => l.id !== from)?.id ?? null;
}

/* ---------- 打开 ---------- */

export interface OpenTabOpts {
  /** 打开到哪个分组，默认当前聚焦分组 */
  groupId?: string;
  /** true 以预览签打开；false 明确要常驻（已有的预览签就地转正）；不给时新开为常驻、已有的保持原样 */
  preview?: boolean;
  /** 只更新那个分组，不抢焦点（非聚焦格的自动重定向） */
  preserveFocus?: boolean;
  /** 已在别的分组打开时，切焦后轻闪那一格（默认闪） */
  flash?: boolean;
}

/**
 * 在分组里打开一张标签：
 * - 已在某个分组：不复制第二份，就地切到它（停留位置以这次为准）；在别的分组时切焦并轻闪那一格；
 * - 没打开过：预览签原地顶替这一组唯一的预览签，常驻签追加到这一组末尾；超出上限挤掉最早的。
 */
export function openTabPure(
  state: PaneLayoutStateV2,
  tab: WorkTab,
  opts: OpenTabOpts = {},
): { state: PaneLayoutStateV2; focusedExisting: boolean; blocked?: boolean } {
  const id: string = tabId(tab);
  const dest: PaneLeaf = (opts.groupId ? findLeaf(state.root, opts.groupId) : undefined) ?? focusedLeafOf(state);
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  const flash: boolean = opts.flash !== false;
  if (home) {
    const prevTab: WorkTab | undefined = home.tabs.find((t: WorkTab) => tabId(t) === id);
    const mergedBrowser: BrowserTabMeta | undefined = tab.type === 'browser' && tab.browser
      && (tab.browser.url || tab.browser.boundTopicKey || tab.browser.control || tab.browser.connTier)
      ? {
        url: tab.browser.url || prevTab?.browser?.url || '',
        controlMode: tab.browser.controlMode ?? prevTab?.browser?.controlMode ?? 'human',
        ...(tab.browser.boundTopicKey || prevTab?.browser?.boundTopicKey
          ? { boundTopicKey: tab.browser.boundTopicKey || prevTab?.browser?.boundTopicKey }
          : {}),
        ...(tab.browser.control || prevTab?.browser?.control
          ? { control: tab.browser.control || prevTab?.browser?.control }
          : {}),
        ...(tab.browser.connTier || prevTab?.browser?.connTier
          ? { connTier: tab.browser.connTier || prevTab?.browser?.connTier }
          : {}),
      }
      : undefined;
    const tabs: WorkTab[] = patchTab(home.tabs, id, {
      ...(opts.preview === false ? { preview: false } : {}),
      title: cleanTabTitle(tab.title),
      route: tab.route ?? null,
      // 从路径解析出来的网页标签不带网址，沿用标签上记着的
      browser: mergedBrowser,
    });
    const root: PaneNode = tabs === home.tabs && home.activeTabId === id
      ? state.root
      : replaceLeaf(state.root, home.id, { ...home, tabs, activeTabId: id });
    if (opts.preserveFocus) return { state: settle(state, root), focusedExisting: false };
    if (home.id !== dest.id) {
      return {
        state: settle(state, root, { ...focusOn(state, home.id), ...(flash ? flashOn(state, home.id) : {}) }),
        focusedExisting: true,
      };
    }
    return { state: settle(state, root, focusOn(state, home.id)), focusedExisting: false };
  }
  const listed: WorkTab[] = opts.preview === true
    ? openPreviewTab(dest.tabs, tab, MAX_WORK_TABS + 1)
    : opts.preview === false
      ? openPermanentTab(dest.tabs, tab, MAX_WORK_TABS + 1)
      : addTab(dest.tabs, tab, MAX_WORK_TABS + 1);
  const capped = tryCapTabs(listed, [id], dest.activeTabId);
  if (capped.blocked || !capped.tabs) {
    return { state, focusedExisting: false, blocked: true };
  }
  const root: PaneNode = replaceLeaf(state.root, dest.id, { ...dest, tabs: capped.tabs, activeTabId: id });
  return { state: settle(state, root, opts.preserveFocus ? {} : focusOn(state, dest.id)), focusedExisting: false };
}

/**
 * 在分组里打开/切回看板：看板本身是一张真实工作签，全站最多只出现在一个分组里；
 * - 看板已在别的分组（前台或后台）：非静默切过去并激活看板签、轻闪那一格；
 * - 非聚焦分组因当前页失效静默回退看板、而看板已在别格时：直接强制关掉这一格失效页，不抢焦点也不出第二个看板；
 * - 看板尚未打开：在目标分组以常驻签打开并激活。
 */
export function openBoardPure(
  state: PaneLayoutStateV2,
  opts: { groupId?: string; preserveFocus?: boolean; flash?: boolean } = {},
): { state: PaneLayoutStateV2; focusedExisting: boolean; blocked?: boolean } {
  const dest: PaneLeaf = (opts.groupId ? findLeaf(state.root, opts.groupId) : undefined) ?? focusedLeafOf(state);
  const home: PaneLeaf | undefined = findGroupOfTab(state, BOARD_TAB_ID);
  if (home && home.id !== dest.id) {
    if (opts.preserveFocus) return { state: closeTabPure(state, dest.activeTabId, dest.id, { force: true }), focusedExisting: false };
    const flash: boolean = opts.flash !== false;
    const hasBoardInHome: boolean = home.tabs.some((t: WorkTab) => tabId(t) === BOARD_TAB_ID);
    let nextHome: PaneLeaf = home;
    if (hasBoardInHome) {
      if (home.activeTabId !== BOARD_TAB_ID) nextHome = { ...home, activeTabId: BOARD_TAB_ID };
    } else {
      const capped = tryCapTabs([...home.tabs, BOARD_TAB], [BOARD_TAB_ID], home.activeTabId);
      if (capped.blocked || !capped.tabs) return { state, focusedExisting: false, blocked: true };
      nextHome = { ...home, tabs: capped.tabs, activeTabId: BOARD_TAB_ID };
    }
    const root: PaneNode = nextHome === home ? state.root : replaceLeaf(state.root, home.id, nextHome);
    return { state: settle(state, root, { ...focusOn(state, home.id), ...(flash ? flashOn(state, home.id) : {}) }), focusedExisting: true };
  }
  return openTabPure(state, BOARD_TAB, { ...opts, preview: false });
}

/** 打开一个目标（看板或标签） */
export function openTargetPure(
  state: PaneLayoutStateV2,
  target: PaneTarget,
  opts: OpenTabOpts = {},
): { state: PaneLayoutStateV2; focusedExisting: boolean; blocked?: boolean } {
  if (target.kind === 'board') return openBoardPure(state, opts);
  const tab: WorkTab | null = targetToWorkTab(target);
  return tab ? openTabPure(state, tab, opts) : openBoardPure(state, opts);
}

/** 切到某个分组 */
export function focusGroupPure(state: PaneLayoutStateV2, groupId: string, opts: { flash?: boolean } = {}): PaneLayoutStateV2 {
  if (!findLeaf(state.root, groupId)) return state;
  if (state.focusedGroupId === groupId && !opts.flash) return state;
  return settle(state, state.root, { ...focusOn(state, groupId), ...(opts.flash ? flashOn(state, groupId) : {}) });
}

/** 把一张预览签转为常驻签（双击标签、正文里滚动/点击/输入、开始拖它） */
export function promoteTabPure(state: PaneLayoutStateV2, id: string): PaneLayoutStateV2 {
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (!home || !home.tabs.some((t: WorkTab) => tabId(t) === id)) return state;
  const tabs: WorkTab[] = patchTab(home.tabs, id, { preview: false });
  return tabs === home.tabs ? state : settle(state, replaceLeaf(state.root, home.id, { ...home, tabs }));
}

/** 设置或取消一张标签的锁定状态：锁定自动转常驻并归入本组左侧，取消锁定回到未锁定区首部 */
export function setTabPinnedPure(state: PaneLayoutStateV2, id: string, pinned: boolean): PaneLayoutStateV2 {
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (!home || !home.tabs.some((t: WorkTab) => tabId(t) === id)) return state;
  const tabs: WorkTab[] = patchTab(home.tabs, id, { pinned, ...(pinned ? { preview: false } : {}) });
  return tabs === home.tabs ? state : settle(state, replaceLeaf(state.root, home.id, { ...home, tabs }));
}

/** 切换一张标签的锁定状态 */
export function toggleTabPinnedPure(state: PaneLayoutStateV2, id: string): PaneLayoutStateV2 {
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  const cur: WorkTab | undefined = home?.tabs.find((t: WorkTab) => tabId(t) === id);
  if (!cur) return state;
  return setTabPinnedPure(state, id, !cur.pinned);
}

/** 更新一张标签的展示标题 */
export function setTabTitlePure(state: PaneLayoutStateV2, id: string, title: string): PaneLayoutStateV2 {
  const clean: string | undefined = cleanTabTitle(title);
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (!clean || !home || id === BOARD_TAB_ID) return state;
  const tabs: WorkTab[] = patchTab(home.tabs, id, { title: clean });
  return tabs === home.tabs ? state : settle(state, replaceLeaf(state.root, home.id, { ...home, tabs }));
}

/** 更新已打开网页签的元数据（网址、四态、连接档位与标题），不改变当前焦点与激活签 */
export function patchBrowserTabMetaPure(
  state: PaneLayoutStateV2,
  key: string,
  patch: { title?: string; browser?: Partial<BrowserTabMeta> },
): PaneLayoutStateV2 {
  const id = `browser:${key}`;
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (!home) return state;
  const prev: WorkTab | undefined = home.tabs.find((t: WorkTab) => tabId(t) === id);
  if (!prev || prev.type !== 'browser') return state;
  const nextBrowser: BrowserTabMeta | undefined = patch.browser
    ? {
      url: patch.browser.url ?? prev.browser?.url ?? '',
      controlMode: patch.browser.controlMode ?? prev.browser?.controlMode ?? 'human',
      ...(patch.browser.boundTopicKey ?? prev.browser?.boundTopicKey
        ? { boundTopicKey: patch.browser.boundTopicKey ?? prev.browser?.boundTopicKey }
        : {}),
      ...(patch.browser.control ?? prev.browser?.control
        ? { control: patch.browser.control ?? prev.browser?.control }
        : {}),
      ...(patch.browser.connTier ?? prev.browser?.connTier
        ? { connTier: patch.browser.connTier ?? prev.browser?.connTier }
        : {}),
    }
    : undefined;
  const tabs: WorkTab[] = patchTab(home.tabs, id, {
    ...(patch.title !== undefined ? { title: cleanTabTitle(patch.title) } : {}),
    ...(nextBrowser ? { browser: nextBrowser } : {}),
  });
  return tabs === home.tabs ? state : settle(state, replaceLeaf(state.root, home.id, { ...home, tabs }));
}

export interface BrowserPreviewBindOpts {
  viewportWidth?: number;
  /** 当前顶层路由路径；若提供且不在可分屏工作区（如设置页 /settings/...），不自动新开预览签 */
  pathname?: string;
  /** 快照里的专项列表，用于把可见专项页绑定到该专项负责人的 topic_key */
  projects?: readonly { readonly key: string; readonly lead_topic_key?: string | null }[];
}

/**
 * 查找当前桌面可见窗格中与浏览器会话 topicKey 绑定的窗格：
 * - 非可分屏顶层路由（如设置页、搜索页）返回 null；
 * - 可见窗格正在看 /topics/<topicKey> 时命中；
 * - 可见窗格正在看某专项页（含子视图）且该专项负责人 lead_topic_key 正是 topicKey 时命中；
 * - 看板、全部动态、管家、新话题、别的话题、别的专项（含其子话题）或非激活背景标签均不命中。
 */
export function findVisibleBrowserOwnerPane(
  state: PaneLayoutStateV2,
  topicKey: string,
  opts: BrowserPreviewBindOpts = {},
): PaneSlot | null {
  const cleanKey: string = topicKey.trim();
  if (!cleanKey) return null;
  if (opts.pathname !== undefined && (isSettingsPath(opts.pathname) || !isSplittableRoute(opts.pathname))) {
    return null;
  }
  const vpW: number = opts.viewportWidth ?? 1440;
  const visible: PaneSlot[] = visiblePanesOf(state, vpW);
  for (const pane of visible) {
    if (pane.target.kind === 'topic' && pane.target.key === cleanKey) {
      return pane;
    }
    if (pane.target.kind === 'project' && opts.projects?.length) {
      const projKey: string = pane.target.key;
      const proj = opts.projects.find((p) => p.key === projKey);
      if (proj?.lead_topic_key && proj.lead_topic_key === cleanKey) {
        return pane;
      }
    }
  }
  return null;
}

/**
 * 话题首次打开网页时在后台放一张斜体预览签（绝不抢当前聚焦窗格的焦点与键盘输入）：
 * - 已打开该网页签：始终原地刷新元数据，不动激活签与焦点；
 * - 未打开：仅当会话所属 topic_key 正处于当前桌面可见窗格（话题页或该专项负责人对应的专项页）时才打开，否则原样返回；
 * - 已分屏：优先放到既非聚焦也非所属窗格的旁侧窗格（否则非聚焦窗格）并切换该侧激活签，焦点牢牢留在原分组；
 * - 单屏且够宽（>=880px）：在右侧劈出新格挂载预览签，焦点仍留在左侧对话格；
 * - 单屏偏窄或单格临时最大化：挂进可见所属窗格标签栏末尾为后台预览签，不切离当前页面。
 */
export function openBackgroundBrowserPreviewPure(
  state: PaneLayoutStateV2,
  tab: WorkTab,
  opts: BrowserPreviewBindOpts = {},
): PaneLayoutStateV2 {
  if (tab.type !== 'browser') return state;
  const id: string = tabId(tab);
  const existing: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (existing) {
    return patchBrowserTabMetaPure(state, tab.key, { title: tab.title, browser: tab.browser });
  }
  const boundKey: string = tab.browser?.boundTopicKey || tab.key;
  const owner: PaneSlot | null = findVisibleBrowserOwnerPane(state, boundKey, opts);
  if (!owner) return state;

  const vpW: number = opts.viewportWidth ?? 1440;
  const view: 'single' | 'split' | 'maximized' = paneViewOf(state, vpW);
  const leaves: PaneLeaf[] = leavesOf(state.root);
  const focused: PaneLeaf = focusedLeafOf(state);
  const entry: WorkTab = makeWorkTab('browser', tab.key, {
    preview: true,
    title: tab.title,
    route: tab.route,
    browser: tab.browser,
  });
  if (view === 'split') {
    const nonFocused: PaneLeaf[] = leaves.filter((l: PaneLeaf) => l.id !== focused.id);
    const nonOwner: PaneLeaf[] = nonFocused.filter((l: PaneLeaf) => l.id !== owner.id);
    const pool: PaneLeaf[] = nonOwner.length > 0 ? nonOwner : nonFocused;
    const besideId: string | null = besideGroupId(state);
    const beside: PaneLeaf | undefined = besideId ? pool.find((l: PaneLeaf) => l.id === besideId) : undefined;
    const dest: PaneLeaf = pool.find((l: PaneLeaf) => l.tabs.some((t: WorkTab) => t.type === 'browser'))
      ?? beside
      ?? pool[0];
    const destKeepPreview: boolean = dest.tabs.some(
      (t: WorkTab) => Boolean(t.preview) && (
        (t.type === 'browser' && t.browser?.control === 'need_human')
        || (dest.id === owner.id && tabId(t) === dest.activeTabId)
      ),
    );
    const rawDest: WorkTab[] = destKeepPreview ? [...dest.tabs, entry] : openPreviewTab(dest.tabs, entry, MAX_WORK_TABS + 1);
    const capped = tryCapTabs(rawDest, [id], dest.activeTabId);
    if (capped.blocked || !capped.tabs) return state;
    const root: PaneNode = replaceLeaf(state.root, dest.id, { ...dest, tabs: capped.tabs, activeTabId: id });
    return settle(state, root, { focusedGroupId: focused.id });
  }
  if (leaves.length === 1 && vpW >= MIN_SPLIT_VIEWPORT_W && focused.tabs.length > 0 && canSplitTo(state, entry, focused.id)) {
    const fresh: PaneLeaf = { type: 'leaf', id: freshGroupId(state), tabs: [entry], activeTabId: id };
    const root: PaneNode = splitLeafAt(state.root, focused.id, 'right', fresh, freshId('s', state.root));
    return settle(state, root, { focusedGroupId: focused.id, maximizedGroupId: null });
  }
  // 窄桌面单组模式或单格临时最大化：当前激活签本身也是预览签时改为追加而非原地替换，防止 activeTabId 悬空或把用户正在看的页顶掉
  const host: PaneLeaf = findLeaf(state.root, owner.id) ?? focused;
  const activeIsPreview: boolean = host.tabs.some(
    (t: WorkTab) => tabId(t) === host.activeTabId && Boolean(t.preview),
  );
  const rawListed: WorkTab[] = activeIsPreview
    ? [...host.tabs, entry]
    : openPreviewTab(host.tabs, entry, MAX_WORK_TABS + 1);
  const capped = tryCapTabs(rawListed, [host.activeTabId, id]);
  if (capped.blocked || !capped.tabs) return state;
  const root: PaneNode = replaceLeaf(state.root, host.id, { ...host, tabs: capped.tabs });
  return settle(state, root, { focusedGroupId: focused.id });
}

/**
 * 主动点开某话题的内置网页签（侧栏小地球 / 对话接手卡片 / ?tab=browser 直达）：
 * - 已打开：直接切过去、转常驻签并轻闪；
 * - 已分屏：优先放到已有网页签的窗格（否则旁侧窗格）并聚焦；
 * - 单屏且够宽（>=880px）：在右侧劈出新格打开（形成左对话、右网页）；
 * - 单屏偏窄：在当前格打开。
 */
export function openBrowserTabBesidePure(
  state: PaneLayoutStateV2,
  tab: WorkTab,
  opts: { viewportWidth?: number } = {},
): PaneLayoutStateV2 {
  if (tab.type !== 'browser') return state;
  const id: string = tabId(tab);
  if (findGroupOfTab(state, id)) {
    return openTabPure(state, tab, { preview: false, flash: true }).state;
  }
  const leaves: PaneLeaf[] = leavesOf(state.root);
  const perm: WorkTab = makeWorkTab('browser', tab.key, {
    preview: false,
    title: tab.title,
    route: tab.route,
    browser: tab.browser,
  });
  if (leaves.length > 1) {
    const browserLeaf: PaneLeaf | undefined = leaves.find((l: PaneLeaf) => l.tabs.some((t: WorkTab) => t.type === 'browser'));
    const besideId: string | null = browserLeaf?.id ?? besideGroupId(state);
    return openTabPure(state, perm, { groupId: besideId ?? undefined, preview: false, flash: false }).state;
  }
  const vpW: number = opts.viewportWidth ?? 1440;
  const focused: PaneLeaf = focusedLeafOf(state);
  if (vpW >= MIN_SPLIT_VIEWPORT_W && canSplitTo(state, perm, focused.id)) {
    return splitTabPure(state, perm, focused.id, 'right');
  }
  return openTabPure(state, perm, { preview: false, flash: false }).state;
}

/* ---------- 关闭 ---------- */

/**
 * 关一张标签（不给分组时按它所在的分组）：
 * - 已锁定标签（pinned: true）默认禁止关闭，须先取消锁定（服务端裁剪失效话题时传 force: true 才强制清理）；
 * - 单分组仅剩看板这一张签时原样留在看板；
 * - 关掉某组最后一张签：多分组时剪掉这片叶子、兄弟撑满；全站只剩这一组时回看板。
 */
export function closeTabPure(
  state: PaneLayoutStateV2,
  id: string,
  groupId?: string,
  opts?: { force?: boolean },
): PaneLayoutStateV2 {
  const home: PaneLeaf | undefined = groupId ? findLeaf(state.root, groupId) : findGroupOfTab(state, id);
  if (!home) return state;
  const multi: boolean = leavesOf(state.root).length > 1;
  const target: WorkTab | undefined = home.tabs.find((t: WorkTab) => tabId(t) === id);
  if (!target) {
    if (id === BOARD_TAB_ID && home.activeTabId === BOARD_TAB_ID) {
      if (home.tabs.length) {
        return settle(state, replaceLeaf(state.root, home.id, { ...home, activeTabId: tabId(home.tabs[home.tabs.length - 1]) }));
      }
      return multi ? pruneLeaf(state, state.root, home.id) : state;
    }
    return state;
  }
  if (target.pinned && !opts?.force) return state;
  if (!multi && home.tabs.length === 1 && target.type === 'board') return state;
  const { leaf, emptied } = takeTab(home, id);
  const root: PaneNode = replaceLeaf(state.root, home.id, leaf);
  if (!emptied) return settle(state, root);
  return multi ? pruneLeaf(state, root, home.id) : settle(state, root, { maximizedGroupId: null });
}

/** 一次关好几张（关闭其他、关闭右侧、关闭全部、快照清理失效标签） */
export function closeTabsPure(
  state: PaneLayoutStateV2,
  ids: Iterable<string>,
  opts?: { force?: boolean },
): PaneLayoutStateV2 {
  let next: PaneLayoutStateV2 = state;
  for (const id of ids) next = closeTabPure(next, id, undefined, opts);
  return next;
}

/** 关掉这一组里除了 keepId 与已锁定标签以外的标签（keepId 不在本组时原样返回，防右键菜单过期误关整组） */
export function closeOtherTabsInGroupPure(state: PaneLayoutStateV2, groupId: string, keepId: string): PaneLayoutStateV2 {
  const leaf: PaneLeaf | undefined = findLeaf(state.root, groupId);
  if (!leaf || !leaf.tabs.some((t: WorkTab) => tabId(t) === keepId)) return state;
  const ids: string[] = leaf.tabs
    .filter((t: WorkTab) => tabId(t) !== keepId && !t.pinned)
    .map(tabId);
  return ids.length ? closeTabsPure(state, ids) : state;
}

/** 关掉这一组里 id 右边所有未锁定的标签 */
export function closeTabsToRightInGroupPure(state: PaneLayoutStateV2, groupId: string, id: string): PaneLayoutStateV2 {
  const leaf: PaneLeaf | undefined = findLeaf(state.root, groupId);
  const idx: number = leaf ? leaf.tabs.findIndex((t: WorkTab) => tabId(t) === id) : -1;
  if (!leaf || idx < 0) return state;
  const ids: string[] = leaf.tabs
    .slice(idx + 1)
    .filter((t: WorkTab) => !t.pinned)
    .map(tabId);
  return ids.length ? closeTabsPure(state, ids) : state;
}

/** 关掉整个分组里的未锁定标签；组内全未锁定时连同该窗格合拢（只剩这一组时回到干净的看板）；有锁定签时仅关未锁定签并保留锁定签 */
export function closeGroupPure(state: PaneLayoutStateV2, groupId: string): PaneLayoutStateV2 {
  const leaf: PaneLeaf | undefined = findLeaf(state.root, groupId);
  if (!leaf) return state;
  const closable: string[] = leaf.tabs.filter((t: WorkTab) => !t.pinned).map(tabId);
  return closable.length ? closeTabsPure(state, closable) : state;
}

/** 判断这一组能不能无损并进相邻分组：至少两个分组，且两组合计标签数不超过上限 MAX_WORK_TABS */
export function canMergeGroup(state: PaneLayoutStateV2, groupId: string): boolean {
  const leaf: PaneLeaf | undefined = findLeaf(state.root, groupId);
  if (!leaf || leavesOf(state.root).length <= 1) return false;
  const { node, heir } = removeLeaf(state.root, groupId);
  const heirLeaf: PaneLeaf | undefined = node && heir ? findLeaf(node, heir) : undefined;
  if (!node || !heirLeaf) return false;
  return heirLeaf.tabs.length + leaf.tabs.length <= MAX_WORK_TABS;
}

/** 比较两次布局状态之间被 12 张上限自动挤掉的标签（供拖放落位后给用户轻提示） */
export function evictedTabsBetween(before: PaneLayoutStateV2, after: PaneLayoutStateV2): WorkTab[] {
  const afterIds = new Set<string>(allTabsOf(after).map(tabId));
  return allTabsOf(before).filter((t: WorkTab) => !afterIds.has(tabId(t)));
}

export interface EvictedNameSource {
  topics?: readonly { key: string; title?: string }[];
  projects?: readonly { key: string; title?: string }[];
}

/** 把被挤掉的标签解析成可读中文名（绝不把 32 位话题 key 或 butler 英文标识直接露给用户） */
export function resolveEvictedTabLabel(tab: WorkTab, snap?: EvictedNameSource | null): string | null {
  if (tab.type === 'board') return '看板';
  if (tab.type === 'butler') return '管家';
  if (tab.type === 'activity') return '全部动态';
  if (tab.type === 'new') return '新话题';
  if (tab.type === 'topic') {
    const fromSnap: string | undefined = snap?.topics?.find((t) => t.key === tab.key)?.title?.trim();
    return fromSnap || tab.title?.trim() || null;
  }
  if (tab.type === 'project') {
    const fromSnap: string | undefined = snap?.projects?.find((p) => p.key === tab.key)?.title?.trim();
    return fromSnap || tab.title?.trim() || null;
  }
  if (tab.type === 'browser') {
    return tab.title?.trim() || tab.browser?.url?.trim() || '内置网页';
  }
  return tab.title?.trim() || null;
}

/** 构造满 12 张挤签轻提示：拿得到中文名就写具体名称，拿不到退回“已收起最早的一张” */
export function formatEvictedToast(evicted: readonly WorkTab[], snap?: EvictedNameSource | null): string | null {
  if (!evicted.length) return null;
  const name: string | null = resolveEvictedTabLabel(evicted[0], snap);
  if (!name) {
    return evicted.length > 1
      ? `目标窗格已满 ${MAX_WORK_TABS} 张，已收起最早的 ${evicted.length} 张`
      : `目标窗格已满 ${MAX_WORK_TABS} 张，已收起最早的一张`;
  }
  const suffix: string = evicted.length > 1 ? ` 等 ${evicted.length} 张` : '';
  return `目标窗格已满 ${MAX_WORK_TABS} 张，已收起最早的「${name}」${suffix}`;
}

/** 构造满 12 张时撤销关闭挤出最早签的轻提示：仅当被挤掉的签确实记入关闭历史时才提示可再按快捷键找回 */
export function formatReopenEvictedToast(
  evicted: readonly WorkTab[],
  snap?: EvictedNameSource | null,
  reopenHint = '⌥⇧T',
): string | null {
  if (!evicted.length) return null;
  const restoreTail: string = evicted.some(isHistoryTrackableTab) ? `，再按 ${reopenHint} 可以找回` : '';
  const name: string | null = resolveEvictedTabLabel(evicted[0], snap);
  if (!name) {
    const target: string = evicted.length > 1 ? `最早的 ${evicted.length} 张` : '最早的一张';
    return `这一格满 ${MAX_WORK_TABS} 张了，先收起了${target}${restoreTail}`;
  }
  const suffix: string = evicted.length > 1 ? `等 ${evicted.length} 张` : '';
  return `这一格满 ${MAX_WORK_TABS} 张了，先收起了「${name}」${suffix}${restoreTail}`;
}

/** 把一个分组并进相邻分组：两组合计超 12 张时原样返回不丢签；未超限时标签一张不丢地挪过去（预览签转正），这一格合拢 */
export function mergeGroupPure(state: PaneLayoutStateV2, groupId: string): PaneLayoutStateV2 {
  const leaf: PaneLeaf | undefined = findLeaf(state.root, groupId);
  if (!leaf || leavesOf(state.root).length <= 1) return state;
  const { node, heir } = removeLeaf(state.root, groupId);
  const heirLeaf: PaneLeaf | undefined = node && heir ? findLeaf(node, heir) : undefined;
  if (!node || !heirLeaf) return state;
  if (heirLeaf.tabs.length + leaf.tabs.length > MAX_WORK_TABS) return state;
  const moved: WorkTab[] = leaf.tabs.map((t: WorkTab) => makeWorkTab(t.type, t.key, { pinned: t.pinned, title: t.title, route: t.route, browser: t.browser }));
  const activeTabId: string = activeTabOf(leaf) ? leaf.activeTabId : heirLeaf.activeTabId;
  const merged: PaneLeaf = { ...heirLeaf, tabs: normalizePinnedOrder([...heirLeaf.tabs, ...moved]), activeTabId };
  return settle(state, replaceLeaf(node, heirLeaf.id, merged), { focusedGroupId: heirLeaf.id, maximizedGroupId: null });
}

/* ---------- 挪动、拆分与拖放 ---------- */

/**
 * 挪一张标签：同组内换位置（锁定区与未锁定区各自排）；跨组时从原组拿出（拖动即转正、保留锁定态）插进目标组对应分区并切焦过去，原组拿空了就剪掉。
 */
export function moveTabPure(state: PaneLayoutStateV2, id: string, toGroupId: string, toIndex?: number): PaneLayoutStateV2 {
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  const dest: PaneLeaf | undefined = findLeaf(state.root, toGroupId);
  if (!home || !dest) return state;
  const prev: WorkTab | undefined = home.tabs.find((t: WorkTab) => tabId(t) === id);
  if (!prev) return state;
  if (home.id === dest.id) {
    if (toIndex === undefined) return state;
    const reordered: WorkTab[] = reorderTabs(home.tabs, id, toIndex);
    if (reordered === home.tabs) return state;
    const tabs: WorkTab[] = patchTab(reordered, id, { preview: false });
    return settle(state, replaceLeaf(state.root, home.id, { ...home, tabs }));
  }
  const moving: WorkTab = makeWorkTab(prev.type, prev.key, { pinned: prev.pinned, title: prev.title, route: prev.route, browser: prev.browser });
  const destTabs: WorkTab[] = [...dest.tabs];
  const destPinCount: number = destTabs.filter((t: WorkTab) => Boolean(t.pinned)).length;
  const rawAt: number = toIndex === undefined ? (moving.pinned ? destPinCount : destTabs.length) : Math.round(toIndex);
  const at: number = moving.pinned
    ? Math.max(0, Math.min(destPinCount, rawAt))
    : Math.max(destPinCount, Math.min(destTabs.length, rawAt));
  destTabs.splice(at, 0, moving);
  const capped = tryCapTabs(destTabs, [id], dest.activeTabId);
  if (capped.blocked || !capped.tabs) return state;
  const { leaf: src, emptied } = takeTab(home, id);
  let root: PaneNode = replaceLeaf(state.root, home.id, src);
  root = replaceLeaf(root, dest.id, { ...dest, tabs: capped.tabs, activeTabId: id });
  const patch: Settle = focusOn(state, dest.id);
  return emptied ? pruneLeaf(state, root, home.id, patch) : settle(state, root, patch);
}

/**
 * 能不能把这张标签拆到目标分组的某条边上：
 * - 单签保护：一组只剩这一张时不能拆到自己旁边（不出空格）；
 * - 拆完分组数不能超过 4（这张标签所在的组被拿空剪掉时，净增为 0）。
 */
export function canSplitTo(state: PaneLayoutStateV2, tab: Pick<WorkTab, 'type' | 'key'>, groupId: string): boolean {
  if (!findLeaf(state.root, groupId)) return false;
  const home: PaneLeaf | undefined = findGroupOfTab(state, tabId(tab));
  if (home && home.id === groupId && home.tabs.length <= 1) return false;
  const freed: number = home && home.id !== groupId && home.tabs.length === 1 ? 1 : 0;
  return leavesOf(state.root).length + 1 - freed <= MAX_PANE_GROUPS;
}

/** 聚焦分组能不能把当前标签拆到右边（⌥\、窗格标签栏的按需拆分图标）：这组至少 2 张、且还有空位 */
export function canSplitActive(state: PaneLayoutStateV2): boolean {
  const leaf: PaneLeaf = focusedLeafOf(state);
  const tab: WorkTab | null = activeTabOf(leaf);
  return Boolean(tab) && canSplitTo(state, tab as WorkTab, leaf.id);
}

/** 把一张标签（已开的或新来的）拆到目标分组的某条边上，劈出的新分组拿到焦点；不允许时原样返回 */
export function splitTabPure(state: PaneLayoutStateV2, tab: WorkTab, groupId: string, zone: EdgeZone): PaneLayoutStateV2 {
  if (!canSplitTo(state, tab, groupId)) return state;
  const id: string = tabId(tab);
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  let root: PaneNode = state.root;
  let moving: WorkTab = makeWorkTab(tab.type, tab.key, { pinned: tab.pinned, title: tab.title, route: tab.route, browser: tab.browser });
  if (home) {
    const prev: WorkTab | undefined = home.tabs.find((t: WorkTab) => tabId(t) === id);
    if (prev) {
      moving = makeWorkTab(prev.type, prev.key, { pinned: prev.pinned, title: prev.title, route: tab.route ?? prev.route, browser: prev.browser });
      const { leaf: src, emptied } = takeTab(home, id);
      root = replaceLeaf(root, home.id, src);
      if (emptied) root = removeLeaf(root, home.id).node ?? root;
    }
  }
  const fresh: PaneLeaf = { type: 'leaf', id: freshGroupId(state, root), tabs: [moving], activeTabId: id };
  root = splitLeafAt(root, groupId, zone, fresh, freshId('s', state.root, root));
  return settle(state, root, { focusedGroupId: fresh.id, maximizedGroupId: null });
}

/** 聚焦分组的当前标签拆到右边（⌥\）；只有 1 张或已满 4 格时原样返回 */
export function splitActiveRightPure(state: PaneLayoutStateV2): PaneLayoutStateV2 {
  const leaf: PaneLeaf = focusedLeafOf(state);
  const tab: WorkTab | null = activeTabOf(leaf);
  return tab ? splitTabPure(state, tab, leaf.id, 'right') : state;
}

/**
 * 拖到某个分组上松手会发生什么（落位预览与真正落下用同一份判断，免得「亮了蓝框却吞掉」）：
 * - 拖的不是标签（看板）：null；
 * - 中央：并进目标组；拖回自己所在组的中央是 null；
 * - 边缘：能拆就劈出新组；单签拖到自己边缘是 null（不给假蓝框）；已满 4 格时退为并进目标组。
 */
export function resolveDropPure(state: PaneLayoutStateV2, tab: WorkTab | null, groupId: string, zone: DropZone): DropPlan | null {
  if (!tab || !findLeaf(state.root, groupId)) return null;
  const home: PaneLeaf | undefined = findGroupOfTab(state, tabId(tab));
  const own: boolean = home?.id === groupId;
  if (zone === 'center') return own ? null : { kind: 'into' };
  if (canSplitTo(state, tab, groupId)) return { kind: 'split', zone };
  return own ? null : { kind: 'into' };
}

/** 照 resolveDropPure 的判断落下：劈出新组，或并进目标组（新来的标签以常驻签打开） */
export function dropOnGroupPure(state: PaneLayoutStateV2, tab: WorkTab | null, groupId: string, zone: DropZone): PaneLayoutStateV2 {
  const plan: DropPlan | null = resolveDropPure(state, tab, groupId, zone);
  if (!plan || !tab) return state;
  if (plan.kind === 'split') return splitTabPure(state, tab, groupId, plan.zone);
  return findGroupOfTab(state, tabId(tab))
    ? moveTabPure(state, tabId(tab), groupId)
    : openTabPure(state, tab, { groupId, preview: false }).state;
}

/**
 * 在旁边打开（⌥ 点击链接、⌘K 里 ⌥回车、会话多选转管家等）：
 * - 只有一组且目标签已在组内但并非当前激活签：把已有标签拆移到右侧新组（保住当前页，不重签）；
 * - 已在别的分组或当前就是目标签：切过去并轻闪；
 * - 已经分了几组：在聚焦分组旁边那一组打开新签；
 * - 只有一组且目标签未打开：在右边劈出新组（看板也算一份内容，所以看着看板时 ⌥ 点开会左看板右新页）。
 */
export function openBesidePure(state: PaneLayoutStateV2, target: PaneTarget): PaneLayoutStateV2 {
  const tab: WorkTab | null = targetToWorkTab(target);
  const id: string = tab ? tabId(tab) : BOARD_TAB_ID;
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (home) {
    if (tab && leavesOf(state.root).length === 1 && home.activeTabId !== id && canSplitTo(state, tab, home.id)) {
      return splitTabPure(state, tab, home.id, 'right');
    }
    return openTargetPure(state, target, { preview: false }).state;
  }
  const beside: string | null = besideGroupId(state);
  if (beside) return openTargetPure(state, target, { groupId: beside, preview: false }).state;
  return tab ? splitTabPure(state, tab, focusedLeafOf(state).id, 'right') : state;
}

/* ---------- 焦点、最大化与比例 ---------- */

/** 按屏幕几何方向切焦（⌥ + 方向键）；最大化或只有一组时不动 */
export function moveFocusByDirectionPure(state: PaneLayoutStateV2, dir: FocusDir): PaneLayoutStateV2 {
  if (state.maximizedGroupId || leavesOf(state.root).length <= 1) return state;
  const hit: string | null = neighborGroupId(state.root, state.focusedGroupId, dir);
  return hit ? settle(state, state.root, { focusedGroupId: hit }) : state;
}

/** 临时最大化 / 还原一个分组（不卸载任何分组，滚动位都在） */
export function toggleMaximizeGroupPure(state: PaneLayoutStateV2, groupId?: string): PaneLayoutStateV2 {
  if (leavesOf(state.root).length <= 1) return state;
  const id: string = groupId ?? state.focusedGroupId;
  if (!findLeaf(state.root, id)) return state;
  return settle(state, state.root, { focusedGroupId: id, maximizedGroupId: state.maximizedGroupId === id ? null : id });
}

export function setSplitRatioPure(state: PaneLayoutStateV2, splitId: string, ratio: number): PaneLayoutStateV2 {
  const r: number = clampRatio(ratio);
  const root: PaneNode = replaceSplit(state.root, splitId, (s: PaneSplit) => (Math.abs(s.ratio - r) < 1e-6 ? s : { ...s, ratio: r }));
  return settle(state, root);
}

/** 复位到 50/50（双击分割线复位那一条；不给 id 时全部复位） */
export function resetSplitRatioPure(state: PaneLayoutStateV2, splitId?: string): PaneLayoutStateV2 {
  const reset = (n: PaneNode): PaneNode => {
    if (n.type === 'leaf') return n;
    const a: PaneNode = reset(n.a);
    const b: PaneNode = reset(n.b);
    const ratio: number = !splitId || n.id === splitId ? 0.5 : n.ratio;
    return a === n.a && b === n.b && ratio === n.ratio ? n : { ...n, a, b, ratio };
  };
  return settle(state, reset(state.root));
}

/** 快照到达后清理已不存在于服务端的标签（正在 ?fetch=1 取回的老话题按 keepTopicKeys 豁免），拿空的分组照常合拢 */
export function pruneGroupTabsPure(
  state: PaneLayoutStateV2,
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): PaneLayoutStateV2 {
  const gone: string[] = allTabsOf(state)
    .filter((t: WorkTab) => !isTabValid(t, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys))
    .map(tabId);
  return gone.length ? closeTabsPure(state, gone, { force: true }) : state;
}

/** 汇总所有正在取回的归档话题 key（覆盖顶层路由、全部分组的全部标签与请求中集合），防止快照到达时误裁剪 */
export function collectFetchingTopicKeys(
  locPathname: string,
  locSearch: string,
  tabs: readonly WorkTab[],
  extraFetchingKeys?: ReadonlySet<string>,
): Set<string> | undefined {
  const out = new Set<string>();
  const isFetch = (s: string | undefined): boolean => Boolean(s && new URLSearchParams(s).get('fetch') === '1');
  const active: WorkTab | null = parseWorkRoute(locPathname);
  if (active?.type === 'topic' && isFetch(locSearch)) out.add(active.key);
  for (const t of tabs) {
    if (t.type === 'topic' && isFetch(t.route?.search)) out.add(t.key);
  }
  if (extraFetchingKeys) {
    for (const k of extraFetchingKeys) {
      if (k) out.add(k);
    }
  }
  return out.size ? out : undefined;
}

/** 匹配分屏专属快捷键（基于物理键码；输入框和输入法组字期间严格豁免；非 macOS 方向切焦改用 Alt+Shift+方向键，避免劫持浏览器 Alt+←/→ 后退前进）。
 *  旧的 ⌥⇧1..4 四格模板键已下线：窗格只由拖拽、⌥ 点开或 ⌥\ 拆出来 */
export function matchSplitShortcut(
  e: SplitShortcutKeyEvent,
  editing = false,
  mac = true,
): SplitShortcutAction | null {
  if (editing || isShortcutBlockedByIme(e)) return null;
  if (!e.altKey || e.ctrlKey || e.metaKey) return null;
  const code: string = e.code ?? '';
  const arrow: FocusDir | null = code === 'ArrowLeft'
    ? 'left'
    : code === 'ArrowRight'
      ? 'right'
      : code === 'ArrowUp'
        ? 'up'
        : code === 'ArrowDown'
          ? 'down'
          : null;
  if (e.shiftKey) {
    if (code === 'Enter' || code === 'NumpadEnter') return { type: 'toggle-maximize' };
    if (code === 'KeyW') return { type: 'close-group' };
    return !mac && arrow ? { type: 'focus-dir', dir: arrow } : null;
  }
  if (code === 'Backslash') return { type: 'split-right' };
  return mac && arrow ? { type: 'focus-dir', dir: arrow } : null;
}

/* ---------- 序列化、持久化与 v1 迁移 ---------- */

function parseNode(raw: unknown, depth: number, ctx: { leaves: number; tabs: Set<string>; board: boolean; ids: Set<string>; badIds: boolean }): PaneNode | null {
  if (!raw || typeof raw !== 'object' || depth > 8) return null;
  const o = raw as Record<string, unknown>;
  const id: string = typeof o.id === 'string' && /^[a-z][a-z0-9_-]{0,23}$/u.test(o.id) ? o.id : '';
  if (!id || ctx.ids.has(id)) ctx.badIds = true;
  ctx.ids.add(id);
  if (o.type === 'leaf') {
    if (ctx.leaves >= MAX_PANE_GROUPS) return null;
    let tabs: WorkTab[] = parseTabList(o.tabs).filter((t: WorkTab) => !ctx.tabs.has(tabId(t)));
    const want: string = typeof o.activeTabId === 'string' ? o.activeTabId : '';
    const hasBoardInTabs: boolean = tabs.some((t: WorkTab) => tabId(t) === BOARD_TAB_ID);
    // 兼容旧版 v2 存档：旧版看板不在 tabs 数组里，而是 activeTabId='board'，读入时无损补成真实看板签
    if (!hasBoardInTabs && !ctx.board && (want === BOARD_TAB_ID || tabs.length === 0)) {
      const pinCount: number = tabs.filter((t: WorkTab) => Boolean(t.pinned)).length;
      const inserted: WorkTab[] = [...tabs];
      inserted.splice(pinCount, 0, BOARD_TAB);
      tabs = capTabsForMigration(inserted, BOARD_TAB_ID);
    }
    tabs = normalizePinnedOrder(tabs);
    for (const t of tabs) ctx.tabs.add(tabId(t));
    if (tabs.some((t: WorkTab) => tabId(t) === BOARD_TAB_ID)) ctx.board = true;
    if (!tabs.length) return null;
    const activeTabId: string = tabs.some((t: WorkTab) => tabId(t) === want) ? want : tabId(tabs[0]);
    ctx.leaves += 1;
    return { type: 'leaf', id, tabs, activeTabId };
  }
  if (o.type === 'split') {
    const a: PaneNode | null = parseNode(o.a, depth + 1, ctx);
    const b: PaneNode | null = parseNode(o.b, depth + 1, ctx);
    if (!a || !b) return a ?? b;
    const dir: SplitDir = o.dir === 'col' ? 'col' : 'row';
    const ratio: number = clampRatio(typeof o.ratio === 'number' ? o.ratio : 0.5);
    return { type: 'split', id, dir, ratio, a, b };
  }
  return null;
}

/** 节点 id 缺了或重了（手改、存坏）时按阅读顺序重新编号 g1.. / s1.. */
function renumber(root: PaneNode): PaneNode {
  let g = 0;
  let s = 0;
  const walk = (n: PaneNode): PaneNode => {
    if (n.type === 'leaf') {
      g += 1;
      return { ...n, id: `g${g}` };
    }
    s += 1;
    const id: string = `s${s}`;
    return { ...n, id, a: walk(n.a), b: walk(n.b) };
  };
  return walk(root);
}

/** 校验并还原 v2 布局（来自 sessionStorage 或 localStorage）；不认识或坏掉的返回 null。
 *  多于 4 格时丢掉多出的格，同一标签出现在两组时只留第一次，看板只留第一格 */
export function parsePaneLayout(raw: string | null): PaneLayoutStateV2 | null {
  if (!raw) return null;
  try {
    const o = JSON.parse(raw) as Record<string, unknown> | null;
    if (!o || typeof o !== 'object' || o.version !== 2) return null;
    const ctx = { leaves: 0, tabs: new Set<string>(), board: false, ids: new Set<string>(), badIds: false };
    const parsed: PaneNode | null = parseNode(o.root, 0, ctx);
    if (!parsed) return null;
    const root: PaneNode = ctx.badIds ? renumber(parsed) : parsed;
    const leaves: PaneLeaf[] = leavesOf(root);
    const focus: string = !ctx.badIds && typeof o.focusedGroupId === 'string' && leaves.some((l: PaneLeaf) => l.id === o.focusedGroupId)
      ? o.focusedGroupId
      : leaves[0].id;
    const max: string | null = !ctx.badIds && leaves.length > 1 && typeof o.maximizedGroupId === 'string' && leaves.some((l: PaneLeaf) => l.id === o.maximizedGroupId)
      ? o.maximizedGroupId
      : null;
    const curFloor: number = maxLeafNum(root) + 1;
    const rawNext: unknown = o.nextGroupNum;
    const nextGroupNum: number | undefined = !ctx.badIds && typeof rawNext === 'number' && Number.isInteger(rawNext) && rawNext > curFloor
      ? rawNext
      : undefined;
    return {
      version: 2,
      root,
      focusedGroupId: focus,
      maximizedGroupId: max,
      flashGroupId: null,
      flashSeq: 0,
      ...(nextGroupNum ? { nextGroupNum } : {}),
    };
  } catch {
    return null;
  }
}

export function serializePaneLayout(state: PaneLayoutStateV2): string {
  return JSON.stringify({
    version: 2,
    root: state.root,
    focusedGroupId: state.focusedGroupId,
    maximizedGroupId: state.maximizedGroupId,
    ...(state.nextGroupNum ? { nextGroupNum: state.nextGroupNum } : {}),
  });
}

/** 旧版分屏模板会话（covey.splitSession.v1）里能用的部分 */
interface SplitSessionV1 {
  mode: 'single' | 'split-2' | 'split-3' | 'split-3-cols' | 'split-4';
  split2Dir: SplitDir;
  panes: { id: string; target: PaneTarget }[];
  focusedPaneId: string;
  maximizedPaneId: string | null;
  ratios: { col: number; row: number; rowR: number; cols3: [number, number] };
}

/** 校验持久化里的单个目标对象（旧版分屏会话、拖放数据都用） */
export function parseTargetObj(raw: unknown): PaneTarget | null {
  if (!raw || typeof raw !== 'object') return null;
  const o = raw as Record<string, unknown>;
  const rawSearch: string = typeof o.search === 'string' ? normalizeSearch(o.search) : '';
  const rawHash: string = typeof o.hash === 'string' ? normalizeHash(o.hash) : '';
  const extras: { search?: string; hash?: string } = {
    ...(rawSearch ? { search: rawSearch } : {}),
    ...(rawHash ? { hash: rawHash } : {}),
  };
  const key: string = typeof o.key === 'string' ? o.key : '';
  if (o.kind === 'board') return { kind: 'board' };
  if (o.kind === 'butler') return { kind: 'butler', ...extras };
  if (o.kind === 'activity') return { kind: 'activity', ...extras };
  if (o.kind === 'new') return { kind: 'new', ...extras };
  if (!key) return null;
  if (o.kind === 'topic') return { kind: 'topic', key, ...extras };
  if (o.kind === 'project') {
    return typeof o.sub === 'string' && o.sub ? { kind: 'project', key, sub: o.sub, ...extras } : { kind: 'project', key, ...extras };
  }
  if (o.kind === 'app') return { kind: 'app', key, ...extras };
  if (o.kind === 'doc' && parseDocKey(key)) return { kind: 'doc', key, ...extras };
  if (o.kind === 'browser') {
    return {
      kind: 'browser',
      key,
      url: typeof o.url === 'string' ? o.url : '',
      controlMode: o.controlMode === 'cua' ? 'cua' : 'human',
      ...(typeof o.boundTopicKey === 'string' && o.boundTopicKey ? { boundTopicKey: o.boundTopicKey } : {}),
      ...extras,
    };
  }
  return null;
}

function parseSplitSessionV1(raw: string | null): SplitSessionV1 | null {
  if (!raw) return null;
  try {
    const o = JSON.parse(raw) as Record<string, unknown> | null;
    if (!o || typeof o !== 'object') return null;
    const counts: Record<SplitSessionV1['mode'], number> = { single: 1, 'split-2': 2, 'split-3': 3, 'split-3-cols': 3, 'split-4': 4 };
    const mode: SplitSessionV1['mode'] = typeof o.mode === 'string' && o.mode in counts ? o.mode as SplitSessionV1['mode'] : 'single';
    const panes: { id: string; target: PaneTarget }[] = [];
    const seenIds = new Set<string>();
    const seenTargets = new Set<string>();
    for (const item of Array.isArray(o.panes) ? o.panes : []) {
      if (!item || typeof item !== 'object') continue;
      const id: unknown = (item as { id?: unknown }).id;
      const target: PaneTarget | null = parseTargetObj((item as { target?: unknown }).target);
      if (typeof id !== 'string' || !id || seenIds.has(id) || !target || seenTargets.has(paneTargetId(target))) continue;
      seenIds.add(id);
      seenTargets.add(paneTargetId(target));
      panes.push({ id, target });
      if (panes.length >= counts[mode]) break;
    }
    if (!panes.length) return null;
    const r = (o.ratios && typeof o.ratios === 'object' ? o.ratios : {}) as Record<string, unknown>;
    const num = (v: unknown, d: number): number => (typeof v === 'number' && Number.isFinite(v) ? v : d);
    const c3: unknown[] = Array.isArray(r.cols3) && r.cols3.length === 2 ? r.cols3 : [1 / 3, 1 / 3];
    const resolved: SplitSessionV1['mode'] = panes.length === 1
      ? 'single'
      : panes.length === 2
        ? 'split-2'
        : panes.length === 3
          ? (mode === 'split-3-cols' ? 'split-3-cols' : 'split-3')
          : 'split-4';
    const focusedPaneId: string = typeof o.focusedPaneId === 'string' && panes.some((p) => p.id === o.focusedPaneId) ? o.focusedPaneId : panes[0].id;
    const maximizedPaneId: string | null = typeof o.maximizedPaneId === 'string' && panes.some((p) => p.id === o.maximizedPaneId) ? o.maximizedPaneId : null;
    return {
      mode: resolved,
      split2Dir: o.split2Dir === 'col' ? 'col' : 'row',
      panes,
      focusedPaneId,
      maximizedPaneId,
      ratios: { col: num(r.col, 0.5), row: num(r.row, 0.5), rowR: num(r.rowR, 0.5), cols3: [num(c3[0], 1 / 3), num(c3[1], 1 / 3)] },
    };
  } catch {
    return null;
  }
}

/** 旧版五种固定模板各自对应的二叉树（每格按旧版索引对应一片叶子） */
function treeOfV1(split: SplitSessionV1, L: PaneLeaf[]): PaneNode {
  const sp = (n: number, dir: SplitDir, ratio: number, a: PaneNode, b: PaneNode): PaneSplit => ({ type: 'split', id: `s${n}`, dir, ratio: clampRatio(ratio), a, b });
  const r = split.ratios;
  switch (split.mode) {
    case 'single': return L[0];
    case 'split-2': return split.split2Dir === 'col' ? sp(1, 'col', r.row, L[0], L[1]) : sp(1, 'row', r.col, L[0], L[1]);
    // 主次 1+2：左通高，右侧上下
    case 'split-3': return sp(1, 'row', r.col, L[0], sp(2, 'col', r.rowR, L[1], L[2]));
    // 三列：第一列占 c1，后两列在剩下的宽度里按 c2 分
    case 'split-3-cols': return sp(1, 'row', r.cols3[0], L[0], sp(2, 'row', r.cols3[1] / Math.max(0.01, 1 - r.cols3[0]), L[1], L[2]));
    // 2×2：旧版索引 0 左上、1 右上、2 左下、3 右下
    case 'split-4': return sp(1, 'row', r.col, sp(2, 'col', r.row, L[0], L[2]), sp(3, 'col', r.row, L[1], L[3]));
  }
}

/**
 * 旧版存储升级为 v2（首次读到时调用一次，不丢已开标签、不抛异常）：
 * - 旧的全局标签（localStorage covey.workTabs.v1）：没在别的窗格上屏的，按原顺序归进旧版聚焦的那一格；
 * - 旧的分屏模板（sessionStorage covey.splitSession.v1）：单 / 双（左右、上下）/ 主次三开 / 三列 / 2×2 各自换成等价的二叉树，
 *   每格的页成为那一组的当前标签（看板格成为只看看板的一组），比例、聚焦与最大化照搬；
 * - 两样都没有时返回 null。
 */
export function migratePaneLayoutV1(rawTabs: string | null, rawSplit: string | null): PaneLayoutStateV2 | null {
  const tabs: WorkTab[] = parseStoredTabs(rawTabs);
  const split: SplitSessionV1 | null = parseSplitSessionV1(rawSplit);
  if (!tabs.length && !split) return null;
  const panes: { id: string; target: PaneTarget }[] = split?.panes ?? [{ id: 'p1', target: { kind: 'board' } }];
  const focusIdx: number = Math.max(0, panes.findIndex((p) => p.id === split?.focusedPaneId));
  const shownIds = new Set<string>(panes.map((p) => paneTargetId(p.target)));
  const leaves: PaneLeaf[] = panes.map((p, i: number): PaneLeaf => {
    const id: string = `g${i + 1}`;
    const own: WorkTab | null = targetToWorkTab(p.target);
    const known: WorkTab | undefined = own ? tabs.find((t: WorkTab) => tabId(t) === tabId(own)) : undefined;
    const ownTab: WorkTab = own
      ? makeWorkTab(own.type, own.key, { preview: known?.preview, pinned: known?.pinned, title: known?.title, route: own.route })
      : BOARD_TAB;
    if (i !== focusIdx) return { type: 'leaf', id, tabs: [ownTab], activeTabId: tabId(ownTab) };
    // 聚焦那一格收下所有没在别格上屏的旧标签，保持原来的先后
    const rest: WorkTab[] = tabs
      .filter((t: WorkTab) => !shownIds.has(tabId(t)) || tabId(t) === tabId(ownTab))
      .map((t: WorkTab) => (tabId(t) === tabId(ownTab) ? ownTab : t));
    const list: WorkTab[] = !rest.some((t: WorkTab) => tabId(t) === tabId(ownTab))
      ? (ownTab.type === 'board' ? [ownTab, ...rest] : [...rest, ownTab])
      : rest;
    const capped: WorkTab[] = capTabsForMigration(list, tabId(ownTab));
    return { type: 'leaf', id, tabs: capped, activeTabId: tabId(ownTab) };
  });
  const root: PaneNode = split && leaves.length > 1 ? treeOfV1(split, leaves) : leaves[0];
  const maxIdx: number = split?.maximizedPaneId ? panes.findIndex((p) => p.id === split.maximizedPaneId) : -1;
  const L: PaneLeaf[] = leaves;
  return {
    version: 2,
    root,
    focusedGroupId: L[focusIdx].id,
    maximizedGroupId: L.length > 1 && maxIdx >= 0 ? L[maxIdx].id : null,
    flashGroupId: null,
    flashSeq: 0,
  };
}

/** 启动时读布局：本浏览器标签页的会话存档 → 上次写下的本地存档 → 旧版 v1 升级 → 空白看板 */
export function loadPaneLayout(read: { session: (k: string) => string | null; local: (k: string) => string | null }): { state: PaneLayoutStateV2; migrated: boolean } {
  const fromSession: PaneLayoutStateV2 | null = parsePaneLayout(read.session(PANE_LAYOUT_KEY));
  if (fromSession) return { state: fromSession, migrated: false };
  const fromLocal: PaneLayoutStateV2 | null = parsePaneLayout(read.local(PANE_LAYOUT_KEY));
  if (fromLocal) return { state: { ...fromLocal, maximizedGroupId: null }, migrated: false };
  const migrated: PaneLayoutStateV2 | null = migratePaneLayoutV1(read.local(WORK_TABS_KEY), read.session(SPLIT_SESSION_V1_KEY));
  return migrated ? { state: migrated, migrated: true } : { state: createInitialPaneLayout(), migrated: false };
}

/* ---------- 运行时 store ---------- */

function loadInitialState(): { state: PaneLayoutStateV2; migrated: boolean } {
  if (typeof window === 'undefined') return { state: createInitialPaneLayout(), migrated: false };
  try {
    return loadPaneLayout({
      session: (k: string) => window.sessionStorage.getItem(k),
      local: (k: string) => window.localStorage.getItem(k),
    });
  } catch {
    // 隐私模式等读不了 WebStorage：从空白看板开始，布局只留在内存里
    return { state: createInitialPaneLayout(), migrated: false };
  }
}

const booted = loadInitialState();
let paneState: PaneLayoutStateV2 = booted.state;
const listeners = new Set<() => void>();
let flashTimer = 0;

const PANE_STORAGE_FLUSH_MS = 120;
let paneDirty = booted.migrated;
let paneFlushTimer: ReturnType<typeof setTimeout> | null = null;
let paneFlushUnloadBound = false;

/** 立即将挂起的窗格布局写入 WebStorage（页面隐藏/卸载与单测调用） */
export function flushPaneLayoutStorage(): void {
  if (paneFlushTimer !== null) {
    if (typeof window !== 'undefined' && typeof window.clearTimeout === 'function') {
      window.clearTimeout(paneFlushTimer as unknown as number);
    } else {
      clearTimeout(paneFlushTimer);
    }
    paneFlushTimer = null;
  }
  if (!paneDirty) return;
  paneDirty = false;
  if (typeof window === 'undefined') return;
  const payload: string = serializePaneLayout(paneState);
  try {
    window.sessionStorage.setItem(PANE_LAYOUT_KEY, payload);
    window.localStorage.setItem(PANE_LAYOUT_KEY, payload);
  } catch {
    // 隐私模式或存储配额满：这次不落盘，内存里的布局照常用，下次改动再试
  }
}

function schedulePaneFlush(): void {
  if (typeof window === 'undefined') return;
  if (!paneFlushUnloadBound && typeof window.addEventListener === 'function') {
    paneFlushUnloadBound = true;
    window.addEventListener('pagehide', flushPaneLayoutStorage);
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushPaneLayoutStorage();
      });
    }
  }
  if (paneFlushTimer !== null) return;
  paneFlushTimer = window.setTimeout(flushPaneLayoutStorage, PANE_STORAGE_FLUSH_MS) as unknown as ReturnType<typeof setTimeout>;
}

if (paneDirty) schedulePaneFlush();

/** 最近关闭标签历史栈上限（支持 Cmd/Ctrl+Shift+T、Option/Alt+Shift+T 与菜单逐条撤销关闭） */
export const MAX_CLOSED_TABS = 20;
export const CLOSED_TABS_KEY = 'covey.closedTabs.v1';

export interface ClosedTabRecord {
  tab: WorkTab;
  groupId: string;
  index: number;
}

function isHistoryTrackableTab(t: WorkTab): boolean {
  return !t.pinned && t.type !== 'browser' && t.type !== 'new';
}

function cleanRestorableTab(t: WorkTab): WorkTab {
  return makeWorkTab(t.type, t.key, { title: t.title, route: t.route, browser: t.browser });
}

/** 校验并还原 sessionStorage 里的最近关闭历史栈（坏数据安全丢弃，排除网页签与新话题签，剥离锁定/预览标记） */
export function parseClosedTabHistory(raw: string | null, max: number = MAX_CLOSED_TABS): ClosedTabRecord[] {
  if (!raw) return [];
  try {
    const arr: unknown = JSON.parse(raw);
    if (!Array.isArray(arr)) return [];
    const seen = new Set<string>();
    const out: ClosedTabRecord[] = [];
    for (let i = arr.length - 1; i >= 0; i -= 1) {
      const item: unknown = arr[i];
      if (!item || typeof item !== 'object') continue;
      const o = item as Record<string, unknown>;
      const parsed: WorkTab | undefined = parseTabList([o.tab], 1)[0];
      if (!parsed || !isHistoryTrackableTab(parsed)) continue;
      const id: string = tabId(parsed);
      if (seen.has(id)) continue;
      seen.add(id);
      const groupId: string = typeof o.groupId === 'string' && o.groupId ? o.groupId : 'g1';
      const index: number = typeof o.index === 'number' && Number.isFinite(o.index) && o.index >= 0 ? Math.floor(o.index) : 0;
      out.push({ tab: cleanRestorableTab(parsed), groupId, index });
      if (out.length >= max) break;
    }
    return out.reverse();
  } catch {
    return [];
  }
}

/** 记录用户显式关闭的标签（跳过锁定签、网页签和新话题签；批量关闭时倒序压栈，逐条恢复可还原原先后顺序） */
export function recordClosedTabsPure(
  history: readonly ClosedTabRecord[],
  prev: PaneLayoutStateV2,
  next: PaneLayoutStateV2,
  max: number = MAX_CLOSED_TABS,
): ClosedTabRecord[] {
  if (next === prev) return history as ClosedTabRecord[];
  const keep = new Set<string>(allTabsOf(next).map(tabId));
  const added: ClosedTabRecord[] = [];
  for (const leaf of leavesOf(prev.root)) {
    leaf.tabs.forEach((t: WorkTab, idx: number) => {
      if (!isHistoryTrackableTab(t)) return;
      if (!keep.has(tabId(t))) {
        added.push({ tab: cleanRestorableTab(t), groupId: leaf.id, index: idx });
      }
    });
  }
  if (!added.length) return history as ClosedTabRecord[];
  added.reverse();
  const addedIds = new Set<string>(added.map((r: ClosedTabRecord) => tabId(r.tab)));
  const merged: ClosedTabRecord[] = [
    ...history.filter((r: ClosedTabRecord) => !addedIds.has(tabId(r.tab))),
    ...added,
  ];
  return merged.length > max ? merged.slice(merged.length - max) : merged;
}

/** 清理历史栈里已被服务端删除的失效话题/专项/应用，避免恢复出死页 */
export function pruneClosedTabHistoryPure(
  history: readonly ClosedTabRecord[],
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): ClosedTabRecord[] {
  if (!history.length) return history as ClosedTabRecord[];
  const next: ClosedTabRecord[] = history.filter((r: ClosedTabRecord) => (
    isTabValid(r.tab, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys)
  ));
  return next.length === history.length ? (history as ClosedTabRecord[]) : next;
}

/** 历史栈里是否还有当前未打开、真正可以找回的标签 */
export function hasReopenableClosedTab(state: PaneLayoutStateV2, history: readonly ClosedTabRecord[]): boolean {
  return history.some((r: ClosedTabRecord) => !findGroupOfTab(state, tabId(r.tab)));
}

/**
 * 撤销关闭最近关掉的标签：
 * - 栈顶记录若已经重新打开在某个窗格里，自动跳过继续往下找下一张真正关掉的标签；
 * - 历史栈里全是已打开的标签时，若其中有后台非激活签则直接切过去，绝不复制第二份；
 * - 原窗格仍在时放回原位（夹在锁定区后），原窗格已合拢时恢复到当前聚焦窗格末尾；
 * - 目标窗格 12 张全部受保护时返回 blocked: true，既不删受保护标签也不丢历史记录。
 */
export function reopenClosedTabPure(
  state: PaneLayoutStateV2,
  history: readonly ClosedTabRecord[],
): { state: PaneLayoutStateV2; history: ClosedTabRecord[]; reopened: ClosedTabRecord | null; evicted: WorkTab[]; blocked?: boolean } {
  if (!history.length) return { state, history: history as ClosedTabRecord[], reopened: null, evicted: [] };
  const rest: ClosedTabRecord[] = [...history];
  let fallbackOpen: ClosedTabRecord | null = null;
  while (rest.length > 0) {
    const rec: ClosedTabRecord = rest.pop() as ClosedTabRecord;
    const id: string = tabId(rec.tab);
    const home: PaneLeaf | undefined = findGroupOfTab(state, id);
    if (home) {
      if (!fallbackOpen && (home.id !== state.focusedGroupId || home.activeTabId !== id)) {
        fallbackOpen = rec;
      }
      continue;
    }
    const origLeaf: PaneLeaf | undefined = findLeaf(state.root, rec.groupId);
    const dest: PaneLeaf = origLeaf ?? focusedLeafOf(state);
    const restored: WorkTab = cleanRestorableTab(rec.tab);
    const nextTabs: WorkTab[] = [...dest.tabs];
    const pinCount: number = nextTabs.filter((t: WorkTab) => Boolean(t.pinned)).length;
    const at: number = origLeaf
      ? Math.max(pinCount, Math.min(nextTabs.length, rec.index))
      : nextTabs.length;
    nextTabs.splice(at, 0, restored);
    const capped = tryCapTabs(nextTabs, [id], dest.activeTabId);
    if (capped.blocked || !capped.tabs) {
      return { state, history: history as ClosedTabRecord[], reopened: null, evicted: [], blocked: true };
    }
    const root: PaneNode = replaceLeaf(state.root, dest.id, { ...dest, tabs: capped.tabs, activeTabId: id });
    const switchedGroup: boolean = dest.id !== state.focusedGroupId;
    const patch: Settle = {
      ...focusOn(state, dest.id),
      ...(switchedGroup ? flashOn(state, dest.id) : {}),
    };
    const nextState: PaneLayoutStateV2 = settle(state, root, patch);
    const evicted: WorkTab[] = evictedTabsBetween(state, nextState);
    const nextHistory: ClosedTabRecord[] = evicted.length
      ? recordClosedTabsPure(rest, state, nextState)
      : rest;
    return { state: nextState, history: nextHistory, reopened: rec, evicted };
  }
  if (fallbackOpen) {
    const res = openTabPure(state, fallbackOpen.tab, { preview: false, flash: true });
    return { state: res.state, history: [], reopened: fallbackOpen, evicted: [] };
  }
  return { state, history: [], reopened: null, evicted: [] };
}

let capBlockedSeq = 0;
const capBlockedListeners = new Set<() => void>();

function emitCapBlocked(): void {
  capBlockedSeq += 1;
  capBlockedListeners.forEach((fn: () => void) => fn());
}

export function useTabCapBlocked(): number {
  return useSyncExternalStore(
    (cb: () => void) => {
      capBlockedListeners.add(cb);
      return () => capBlockedListeners.delete(cb);
    },
    () => capBlockedSeq,
    () => 0,
  );
}

/** 显式关闭、快照清理或文档/产物临时签被替换产出的淘汰批次：话题临时签替换不淘汰以留给 LRU 快切，大体积文档/产物临时签被替换时同步释放保活窗格 */
export interface TabEvictionBatch {
  seq: number;
  ids: readonly string[];
}

let closedBatch: TabEvictionBatch = { seq: 0, ids: [] };
const closedListeners = new Set<() => void>();

/** 打开类操作挤掉的标签只淘汰文档（话题留给保活池的 LRU）；关闭与清理淘汰全部 */
type EvictScope = 'all' | 'docs';

function emitClosedTabs(prev: PaneLayoutStateV2, next: PaneLayoutStateV2, scope: EvictScope): void {
  const keep = new Set<string>(allTabsOf(next).map(tabId));
  const removed: string[] = allTabsOf(prev)
    .filter((t: WorkTab) => !keep.has(tabId(t)) && (scope === 'all' || t.type === 'doc'))
    .map(tabId);
  if (!removed.length) return;
  closedBatch = { seq: closedBatch.seq + 1, ids: removed };
  closedListeners.forEach((fn: () => void) => fn());
}

export const getClosedWorkTabs = (): TabEvictionBatch => closedBatch;

export function useClosedWorkTabs(): TabEvictionBatch {
  return useSyncExternalStore(
    (cb: () => void) => {
      closedListeners.add(cb);
      return () => closedListeners.delete(cb);
    },
    () => closedBatch,
  );
}

function commit(next: PaneLayoutStateV2, scope: EvictScope = 'all'): PaneLayoutStateV2 {
  if (next === paneState) return paneState;
  const prev: PaneLayoutStateV2 = paneState;
  const flashChanged: boolean = next.flashSeq !== prev.flashSeq && Boolean(next.flashGroupId);
  paneState = next;
  paneDirty = true;
  schedulePaneFlush();
  if (next.root !== prev.root) emitClosedTabs(prev, next, scope);
  listeners.forEach((fn: () => void) => fn());
  if (flashChanged && typeof window !== 'undefined') {
    if (flashTimer) window.clearTimeout(flashTimer);
    const seq: number = paneState.flashSeq;
    flashTimer = window.setTimeout(() => {
      flashTimer = 0;
      if (paneState.flashSeq === seq && paneState.flashGroupId) {
        paneState = { ...paneState, flashGroupId: null };
        listeners.forEach((fn: () => void) => fn());
      }
    }, 620);
  }
  return paneState;
}

export const getPaneLayout = (): PaneLayoutStateV2 => paneState;

export function usePaneLayout(): PaneLayoutStateV2 {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => paneState,
    () => paneState,
  );
}

let flatCache: { root: PaneNode; tabs: WorkTab[] } = { root: paneState.root, tabs: allTabsOf(paneState) };

/** 全部分组的标签摊平（同一棵树返回同一个数组，订阅方不会白重画） */
export function getWorkTabs(): readonly WorkTab[] {
  if (flatCache.root !== paneState.root) flatCache = { root: paneState.root, tabs: allTabsOf(paneState) };
  return flatCache.tabs;
}

export function useWorkTabs(): readonly WorkTab[] {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    getWorkTabs,
    getWorkTabs,
  );
}

/** 侧栏单击、双击等交互和紧接着的那次打开之间的约定：这张标签该以预览签还是常驻签进来、带什么标题（2 秒内有效；
 *  同一次操作可能先后约好两张，比如「左原话题、右产物」，所以按标签分开记） */
const pendingOpens = new Map<string, { preview: boolean; title?: string; at: number }>();
const PENDING_OPEN_MS = 2000;

function takePendingOpen(id: string): { preview: boolean; title?: string } | null {
  const now: number = Date.now();
  const hit = pendingOpens.get(id);
  pendingOpens.delete(id);
  for (const [k, v] of pendingOpens) {
    if (now - v.at >= PENDING_OPEN_MS) pendingOpens.delete(k);
  }
  return hit && now - hit.at < PENDING_OPEN_MS ? { preview: hit.preview, ...(hit.title ? { title: hit.title } : {}) } : null;
}

/** 标记即将通过单击侧栏或产物行进入的目标页应以临时预览签打开 */
export function markPendingPreview(item: WorkTab): void {
  const title: string | undefined = cleanTabTitle(item.title);
  pendingOpens.set(tabId(item), { preview: true, at: Date.now(), ...(title ? { title } : {}) });
}

/** 以常驻签打开：已在某个分组就原地转正（顺带补标题）；还没打开的，让紧接着的那次打开以常驻签进来 */
export function openWorkTabPermanent(item: WorkTab): void {
  const id: string = tabId(item);
  const title: string | undefined = cleanTabTitle(item.title);
  if (findGroupOfTab(paneState, id)) {
    pendingOpens.delete(id);
    let next: PaneLayoutStateV2 = promoteTabPure(paneState, id);
    if (title) next = setTabTitlePure(next, id, title);
    commit(next);
    return;
  }
  pendingOpens.set(id, { preview: false, at: Date.now(), ...(title ? { title } : {}) });
}

export function promoteWorkTab(target: WorkTab | string): void {
  commit(promoteTabPure(paneState, typeof target === 'string' ? target : tabId(target)));
}

export function togglePaneTabPinned(target: WorkTab | string): PaneLayoutStateV2 {
  return commit(toggleTabPinnedPure(paneState, typeof target === 'string' ? target : tabId(target)));
}

/** 若当前路由对应一个临时预览签，则原地转为常驻签 */
export function promoteActivePreview(pathname: string): void {
  const parsed: WorkTab | null = parseWorkRoute(pathname);
  if (parsed) promoteWorkTab(parsed);
}

/** 判断指定项当前是否以预览签打开着 */
export function isWorkTabPreview(target: WorkTab | string): boolean {
  const id: string = typeof target === 'string' ? target : tabId(target);
  return getWorkTabs().some((t: WorkTab) => tabId(t) === id && Boolean(t.preview));
}

/** 为已打开的工作签补全或更新持久化标题（用于产物签在拉取回执或轮次到位后固化真实文件名） */
export function setWorkTabTitle(target: WorkTab | string, title: string): void {
  commit(setTabTitlePure(paneState, typeof target === 'string' ? target : tabId(target), title));
}

/** 打开一个目标到分组（默认聚焦分组）：侧栏单击约好的预览签、双击约好的常驻签与标题在这里兑现 */
export function openTargetInGroup(
  target: PaneTarget,
  opts: Omit<OpenTabOpts, 'preview'> = {},
): { state: PaneLayoutStateV2; focusedExisting: boolean; blocked?: boolean } {
  if (target.kind === 'board') {
    const res = openBoardPure(paneState, opts);
    if (res.blocked) {
      emitCapBlocked();
      return { state: paneState, focusedExisting: false, blocked: true };
    }
    return { state: commit(res.state), focusedExisting: res.focusedExisting };
  }
  const tab: WorkTab | null = targetToWorkTab(target);
  if (!tab) {
    const res = openBoardPure(paneState, opts);
    if (res.blocked) {
      emitCapBlocked();
      return { state: paneState, focusedExisting: false, blocked: true };
    }
    return { state: commit(res.state), focusedExisting: res.focusedExisting };
  }
  const pending = takePendingOpen(tabId(tab));
  const res = openTabPure(paneState, pending?.title ? { ...tab, title: pending.title } : tab, { ...opts, preview: pending?.preview });
  if (res.blocked) {
    emitCapBlocked();
    return { state: paneState, focusedExisting: false, blocked: true };
  }
  return { state: commit(res.state, 'docs'), focusedExisting: res.focusedExisting };
}

/** 外部路由（地址栏深链、前进后退、站内链接）向聚焦分组同步；也记下上次停留路径。看板与标签都不在聚焦分组时才动 */
export function syncRouteToPanes(pathname: string, search = '', hash = ''): PaneLayoutStateV2 {
  if (isSettingsPath(pathname)) return paneState;
  rememberWorkPath(pathname, search);
  const target: PaneTarget | null = parsePaneTarget(pathname, search, hash);
  if (!target) return paneState;
  if (paneTargetPath(focusedPaneOf(paneState).target) === paneTargetPath(target)) return paneState;
  return openTargetInGroup(target, { flash: true }).state;
}

/** ⌥ 点开 / ⌘K 里 ⌥回车：在旁边打开 */
export function openTargetBeside(target: PaneTarget): PaneLayoutStateV2 {
  const id: string = paneTargetId(target);
  const beside: string | null = besideGroupId(paneState);
  const besideLeaf: PaneLeaf | undefined = beside ? findLeaf(paneState.root, beside) : undefined;
  if (besideLeaf && !findGroupOfTab(paneState, id) && !canAcceptNewTabInGroup(besideLeaf, id)) {
    emitCapBlocked();
    return paneState;
  }
  return commit(withPendingTitle(openBesidePure(paneState, target), target), 'docs');
}

/** 拖放、旁边打开这类不走路由的打开，也兑现约好的标题（新开的标签总是常驻签） */
function withPendingTitle(next: PaneLayoutStateV2, target: PaneTarget): PaneLayoutStateV2 {
  const id: string = paneTargetId(target);
  const title: string | undefined = takePendingOpen(id)?.title;
  return title ? setTabTitlePure(next, id, title) : next;
}

export function focusPaneGroup(groupId: string, opts: { flash?: boolean } = {}): PaneLayoutStateV2 {
  return commit(focusGroupPure(paneState, groupId, opts));
}

let closedTabHistory: ClosedTabRecord[] = (() => {
  try {
    return typeof window === 'undefined' ? [] : parseClosedTabHistory(window.sessionStorage.getItem(CLOSED_TABS_KEY));
  } catch {
    return [];
  }
})();
const closedHistoryListeners = new Set<() => void>();

function saveClosedTabHistory(next: ClosedTabRecord[]): void {
  if (next === closedTabHistory) return;
  closedTabHistory = next;
  if (typeof window !== 'undefined') {
    try {
      if (next.length) window.sessionStorage.setItem(CLOSED_TABS_KEY, JSON.stringify(next));
      else window.sessionStorage.removeItem(CLOSED_TABS_KEY);
    } catch {
      // 隐私模式或存储配额满：仅保留内存历史栈
    }
  }
  closedHistoryListeners.forEach((fn: () => void) => fn());
}

export const getClosedTabHistory = (): readonly ClosedTabRecord[] => closedTabHistory;

export function useClosedTabHistory(): readonly ClosedTabRecord[] {
  return useSyncExternalStore(
    (cb: () => void) => {
      closedHistoryListeners.add(cb);
      return () => closedHistoryListeners.delete(cb);
    },
    () => closedTabHistory,
    () => closedTabHistory,
  );
}

export function clearClosedTabHistory(): void {
  saveClosedTabHistory([]);
}

function commitClose(next: PaneLayoutStateV2): PaneLayoutStateV2 {
  const prev: PaneLayoutStateV2 = paneState;
  const out: PaneLayoutStateV2 = commit(next);
  if (out !== prev) saveClosedTabHistory(recordClosedTabsPure(closedTabHistory, prev, out));
  return out;
}

export function reopenLastClosedTab(): { state: PaneLayoutStateV2; reopened: ClosedTabRecord | null; evicted: WorkTab[]; blocked?: boolean } {
  const { state: next, history, reopened, evicted, blocked } = reopenClosedTabPure(paneState, closedTabHistory);
  if (blocked) {
    emitCapBlocked();
    return { state: paneState, reopened: null, evicted: [], blocked: true };
  }
  saveClosedTabHistory(history);
  return { state: commit(next, 'docs'), reopened, evicted };
}

export function closePaneTab(id: string, groupId?: string): PaneLayoutStateV2 {
  return commitClose(closeTabPure(paneState, id, groupId));
}

export function closePaneTabs(ids: Iterable<string>): PaneLayoutStateV2 {
  return commitClose(closeTabsPure(paneState, ids));
}

export function closeOtherTabsInGroup(groupId: string, keepId: string): PaneLayoutStateV2 {
  return commitClose(closeOtherTabsInGroupPure(paneState, groupId, keepId));
}

export function closeTabsToRightInGroup(groupId: string, id: string): PaneLayoutStateV2 {
  return commitClose(closeTabsToRightInGroupPure(paneState, groupId, id));
}

export function closePaneGroup(groupId: string): PaneLayoutStateV2 {
  return commitClose(closeGroupPure(paneState, groupId));
}

export function mergePaneGroup(groupId: string): PaneLayoutStateV2 {
  return commit(mergeGroupPure(paneState, groupId), 'docs');
}

export function movePaneTab(id: string, toGroupId: string, toIndex?: number): PaneLayoutStateV2 {
  const home: PaneLeaf | undefined = findGroupOfTab(paneState, id);
  const dest: PaneLeaf | undefined = findLeaf(paneState.root, toGroupId);
  if (home && dest && home.id !== dest.id && !canAcceptNewTabInGroup(dest, id)) {
    emitCapBlocked();
    return paneState;
  }
  return commit(moveTabPure(paneState, id, toGroupId, toIndex), 'docs');
}

/** 从指定分组把某张标签拆到目标方向的新窗格（标签右键菜单「向右/向下拆分」与窗格按需拆分图标共用） */
export function splitTabFromGroup(tab: WorkTab, groupId: string, zone: EdgeZone): PaneLayoutStateV2 {
  return commit(splitTabPure(paneState, tab, groupId, zone), 'docs');
}

/** 拖到某窗格标签栏指定缝隙落下：已开标签原地排序或跨组移入，新来的（如侧栏拖入）以常驻签插入该缝隙 */
export function dropOnTabBarPure(
  state: PaneLayoutStateV2,
  tab: WorkTab | null,
  toGroupId: string,
  gapIndex: number,
): PaneLayoutStateV2 {
  if (!tab || !findLeaf(state.root, toGroupId)) return state;
  const id: string = tabId(tab);
  const home: PaneLeaf | undefined = findGroupOfTab(state, id);
  if (home) {
    if (home.id === toGroupId) {
      const fromIdx: number = home.tabs.findIndex((t: WorkTab) => tabId(t) === id);
      if (fromIdx < 0 || gapIndex === fromIdx || gapIndex === fromIdx + 1) return state;
      const postIdx: number = gapIndex > fromIdx ? gapIndex - 1 : gapIndex;
      return moveTabPure(state, id, toGroupId, postIdx);
    }
    return moveTabPure(state, id, toGroupId, gapIndex);
  }
  const dest: PaneLeaf | undefined = findLeaf(state.root, toGroupId);
  if (!dest) return state;
  const perm: WorkTab = makeWorkTab(tab.type, tab.key, { pinned: tab.pinned, title: tab.title, route: tab.route, browser: tab.browser });
  const nextTabs: WorkTab[] = [...dest.tabs];
  const pinCount: number = nextTabs.filter((t: WorkTab) => Boolean(t.pinned)).length;
  const rawAt: number = Math.round(gapIndex);
  const at: number = perm.pinned
    ? Math.max(0, Math.min(pinCount, rawAt))
    : Math.max(pinCount, Math.min(nextTabs.length, rawAt));
  nextTabs.splice(at, 0, perm);
  const capped = tryCapTabs(nextTabs, [id], dest.activeTabId);
  if (capped.blocked || !capped.tabs) return state;
  const root: PaneNode = replaceLeaf(state.root, dest.id, { ...dest, tabs: capped.tabs, activeTabId: id });
  return settle(state, root, focusOn(state, dest.id));
}

export function dropOnTabBar(target: PaneTarget, toGroupId: string, gapIndex: number): PaneLayoutStateV2 {
  const id: string = paneTargetId(target);
  const home: PaneLeaf | undefined = findGroupOfTab(paneState, id);
  const dest: PaneLeaf | undefined = findLeaf(paneState.root, toGroupId);
  if (dest && home?.id !== dest.id && !canAcceptNewTabInGroup(dest, id)) {
    emitCapBlocked();
    return paneState;
  }
  return commit(withPendingTitle(dropOnTabBarPure(paneState, targetToWorkTab(target), toGroupId, gapIndex), target), 'docs');
}

export function dropOnPaneGroup(target: PaneTarget, groupId: string, zone: DropZone): PaneLayoutStateV2 {
  const tab: WorkTab | null = targetToWorkTab(target);
  const plan: DropPlan | null = resolveDropPure(paneState, tab, groupId, zone);
  if (plan?.kind === 'into' && tab) {
    const id: string = tabId(tab);
    const home: PaneLeaf | undefined = findGroupOfTab(paneState, id);
    const dest: PaneLeaf | undefined = findLeaf(paneState.root, groupId);
    if (dest && home?.id !== dest.id && !canAcceptNewTabInGroup(dest, id)) {
      emitCapBlocked();
      return paneState;
    }
  }
  return commit(withPendingTitle(dropOnGroupPure(paneState, tab, groupId, zone), target), 'docs');
}

export function splitActiveGroupRight(): PaneLayoutStateV2 {
  return commit(splitActiveRightPure(paneState));
}

export function moveFocusByDirection(dir: FocusDir): PaneLayoutStateV2 {
  return commit(moveFocusByDirectionPure(paneState, dir));
}

export function toggleMaximizePaneGroup(groupId?: string): PaneLayoutStateV2 {
  return commit(toggleMaximizeGroupPure(paneState, groupId));
}

export function setSplitRatio(splitId: string, ratio: number): PaneLayoutStateV2 {
  return commit(setSplitRatioPure(paneState, splitId, ratio));
}

export function resetSplitRatio(splitId?: string): PaneLayoutStateV2 {
  return commit(resetSplitRatioPure(paneState, splitId));
}

/** 为已打开的网页签更新网址、四态、连接档位与标题（不抢焦点） */
export function patchBrowserTabMeta(key: string, patch: { title?: string; browser?: Partial<BrowserTabMeta> }): PaneLayoutStateV2 {
  return commit(patchBrowserTabMetaPure(paneState, key, patch));
}

/** 话题首次打开网页时仅在所属页面正可见于当前窗格（或网页签已打开待刷新元数据）时更新布局，绝不抢当前焦点 */
export function openBackgroundBrowserPreview(tab: WorkTab, opts: BrowserPreviewBindOpts = {}): PaneLayoutStateV2 {
  return commit(
    openBackgroundBrowserPreviewPure(paneState, tab, {
      ...opts,
      viewportWidth: opts.viewportWidth ?? viewportMetrics.viewportWidth,
    }),
    'docs',
  );
}

/** 点击侧栏小地球 / 接手卡片 / ?tab=browser 时在右侧打开或聚焦网页签 */
export function openBrowserTabBeside(tab: WorkTab, viewportWidth?: number): PaneLayoutStateV2 {
  return commit(openBrowserTabBesidePure(paneState, tab, { viewportWidth: viewportWidth ?? viewportMetrics.viewportWidth }), 'docs');
}

/** 线上快照到达后清理失效标签、失效关闭历史与失效的冷启恢复路径 */
export function prunePaneTabs(
  topicKeys: ReadonlySet<string>,
  projectKeys: ReadonlySet<string>,
  keepTopicKeys?: ReadonlySet<string>,
  hasButler = true,
  appKeys?: ReadonlySet<string>,
  browserTopicKeys?: ReadonlySet<string>,
): PaneLayoutStateV2 {
  pruneLastWorkPath(topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys);
  saveClosedTabHistory(pruneClosedTabHistoryPure(closedTabHistory, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys));
  return commit(pruneGroupTabsPure(paneState, topicKeys, projectKeys, keepTopicKeys, hasButler, appKeys, browserTopicKeys));
}

/* ---------- 拖拽停靠实时态（供标签栏 / 侧栏共享） ---------- */

/** 拖到某窗格标签栏上的插入线位置 */
export interface TabInsertTarget {
  groupId: string;
  /** 插入缝隙索引（0..该组标签数） */
  index: number;
  /** 贴在哪张标签旁边画 2px 竖线；目标分组尚无标签时为空串 */
  anchorTabId: string;
  side: 'before' | 'after';
}

export interface SplitDragSession {
  target: PaneTarget;
  label: string;
  hoverGroupId: string | null;
  hoverZone: DropZone | null;
  /** 此刻松手会发生什么；null 表示这里不能放（不画落位框） */
  plan: DropPlan | null;
  /** 悬停在某窗格标签栏上的精确插入位置（优先于窗格边缘停靠） */
  tabInsert: TabInsertTarget | null;
  /** 单签窗格把唯一标签拖到自己边缘时标记为 true，仅在拖影轻提示，绝不画假蓝框 */
  blockedSingle?: boolean;
  clientX: number;
  clientY: number;
}

let dragSession: SplitDragSession | null = null;
const dragListeners = new Set<() => void>();

export function setSplitDrag(next: SplitDragSession | null): void {
  const sameInsert: boolean = Boolean(
    (!dragSession?.tabInsert && !next?.tabInsert)
    || (
      dragSession?.tabInsert && next?.tabInsert
      && dragSession.tabInsert.groupId === next.tabInsert.groupId
      && dragSession.tabInsert.index === next.tabInsert.index
      && dragSession.tabInsert.anchorTabId === next.tabInsert.anchorTabId
      && dragSession.tabInsert.side === next.tabInsert.side
    ),
  );
  if (
    dragSession === next
    || (
      dragSession && next
      && dragSession.hoverGroupId === next.hoverGroupId
      && dragSession.hoverZone === next.hoverZone
      && dragSession.plan?.kind === next.plan?.kind
      && Boolean(dragSession.blockedSingle) === Boolean(next.blockedSingle)
      && sameInsert
      && Math.abs(dragSession.clientX - next.clientX) < 1
      && Math.abs(dragSession.clientY - next.clientY) < 1
      && paneTargetId(dragSession.target) === paneTargetId(next.target)
    )
  ) return;
  dragSession = next;
  dragListeners.forEach((fn: () => void) => fn());
}

export const getSplitDrag = (): SplitDragSession | null => dragSession;

export function useSplitDrag(): SplitDragSession | null {
  return useSyncExternalStore(
    (cb: () => void) => {
      dragListeners.add(cb);
      return () => dragListeners.delete(cb);
    },
    () => dragSession,
    () => null,
  );
}

function probeTabBar(
  target: PaneTarget,
  clientX: number,
  clientY: number,
): { overBar: boolean; insert: TabInsertTarget | null } {
  if (typeof document === 'undefined') return { overBar: false, insert: null };
  const tab: WorkTab | null = targetToWorkTab(target);
  if (!tab) return { overBar: false, insert: null };
  const movingId: string = tabId(tab);
  const home: PaneLeaf | undefined = findGroupOfTab(paneState, movingId);
  const bars: NodeListOf<HTMLElement> = document.querySelectorAll<HTMLElement>('[data-tabbar-group]');
  for (const bar of bars) {
    const br: DOMRect = bar.getBoundingClientRect();
    if (br.width <= 0 || br.height <= 0) continue;
    if (clientX < br.left || clientX > br.right || clientY < br.top - 4 || clientY > br.bottom + 6) continue;
    const gid: string | undefined = bar.dataset.tabbarGroup;
    if (!gid || !findLeaf(paneState.root, gid)) continue;
    const destLeaf: PaneLeaf | undefined = findLeaf(paneState.root, gid);
    if (!destLeaf) continue;
    const strip: HTMLElement = bar.querySelector<HTMLElement>('.wt-strip') ?? bar;
    const tabEls: HTMLElement[] = [...strip.querySelectorAll<HTMLElement>('.wt-tab[data-tab-id]')]
      .filter((el: HTMLElement) => Boolean(el.dataset.tabId));
    let ins: TabInsertTarget | null = null;
    for (let i = 0; i < tabEls.length; i += 1) {
      const tr: DOMRect = tabEls[i].getBoundingClientRect();
      if (clientX <= tr.right) {
        const side: 'before' | 'after' = clientX < tr.left + tr.width / 2 ? 'before' : 'after';
        ins = {
          groupId: gid,
          index: side === 'before' ? i : i + 1,
          anchorTabId: tabEls[i].dataset.tabId ?? '',
          side,
        };
        break;
      }
    }
    if (!ins) {
      const lastId: string = tabEls.length ? (tabEls[tabEls.length - 1].dataset.tabId ?? '') : '';
      ins = { groupId: gid, index: tabEls.length, anchorTabId: lastId, side: 'after' };
    }
    const movingPinned: boolean = Boolean(home?.tabs.find((t: WorkTab) => tabId(t) === movingId)?.pinned);
    const pinCount: number = destLeaf.tabs.filter((t: WorkTab) => Boolean(t.pinned)).length;
    const inZone: boolean = movingPinned
      ? ins.index >= 0 && ins.index <= pinCount
      : ins.index >= pinCount && ins.index <= tabEls.length;
    if (!inZone) return { overBar: true, insert: null };
    if (home && home.id === gid) {
      if (home.tabs.length <= 1) return { overBar: true, insert: null };
      const fromIdx: number = home.tabs.findIndex((t: WorkTab) => tabId(t) === movingId);
      if (fromIdx >= 0 && (ins.index === fromIdx || ins.index === fromIdx + 1)) return { overBar: true, insert: null };
    }
    return { overBar: true, insert: ins };
  }
  return { overBar: false, insert: null };
}

/** 命中某窗格 38px 标签栏的插入缝隙（同组原地不动与单签自拖过滤掉，不闪无意义插入线） */
export function hitTestTabBar(
  target: PaneTarget,
  clientX: number,
  clientY: number,
): TabInsertTarget | null {
  return probeTabBar(target, clientX, clientY).insert;
}

/** 根据指针坐标在页面可见窗格中查找悬停命中的分组与 28% 边缘停靠区（以正文区 .kp-body 框为准，避开顶部 38px 标签栏） */
export function hitTestSplitPane(clientX: number, clientY: number): { paneId: string; zone: DropZone } | null {
  if (typeof document === 'undefined') return null;
  const nodes: NodeListOf<HTMLElement> = document.querySelectorAll<HTMLElement>('.sp-stage > .kp[data-pane-id]:not(.kp-off)');
  for (const el of nodes) {
    const body: HTMLElement | null = el.querySelector<HTMLElement>('.kp-body');
    const rect: DOMRect = body && body.getBoundingClientRect().height > 0
      ? body.getBoundingClientRect()
      : el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    if (clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom) {
      const paneId: string | undefined = el.dataset.paneId;
      if (paneId) {
        return { paneId, zone: resolveDropZone(clientX, clientY, rect) };
      }
    }
  }
  return null;
}

/** 拖着某个目标经过指针处时的落位判断（先判窗格标签栏插入线，再判窗格正文 28% 边缘/中央） */
export function dragHoverAt(
  target: PaneTarget,
  clientX: number,
  clientY: number,
): Pick<SplitDragSession, 'hoverGroupId' | 'hoverZone' | 'plan' | 'tabInsert' | 'blockedSingle'> {
  const barHit = probeTabBar(target, clientX, clientY);
  if (barHit.overBar) {
    return { hoverGroupId: null, hoverZone: null, plan: null, tabInsert: barHit.insert, blockedSingle: false };
  }
  const hit = hitTestSplitPane(clientX, clientY);
  if (!hit) return { hoverGroupId: null, hoverZone: null, plan: null, tabInsert: null, blockedSingle: false };
  const tab: WorkTab | null = targetToWorkTab(target);
  const plan: DropPlan | null = resolveDropPure(paneState, tab, hit.paneId, hit.zone);
  const home: PaneLeaf | undefined = tab ? findGroupOfTab(paneState, tabId(tab)) : undefined;
  const blockedSingle: boolean = Boolean(!plan && home && home.id === hit.paneId && home.tabs.length <= 1 && hit.zone !== 'center');
  return { hoverGroupId: hit.paneId, hoverZone: hit.zone, plan, tabInsert: null, blockedSingle };
}

/** 把目标路径还原回工作标签（若适用）供打开时自动入标签栏 */
export const targetWorkTabPath = (target: PaneTarget): string => {
  const tab: WorkTab | null = targetToWorkTab(target);
  return tab ? tabPath(tab) : '/';
};

export const isSplittableRoute = (pathname: string): boolean => parsePaneTarget(pathname) !== null;

/** 换了聚焦格以后地址该去哪：在分屏页上跟成聚焦格的地址（已经一样就返回 null 不动）。
 * 停在搜索、新话题、话题列表这类不进分屏的页面时：leave 为真（点标签、⌥数字切签）就离开这一页去聚焦格，
 * 否则只换聚焦格、地址不动，用户看到的就是“点了没反应”；leave 为假（关签、改布局）留在原页 */
export function paneFocusUrl(
  loc: { pathname: string; search: string; hash: string },
  next: PaneLayoutStateV2,
  leave: boolean,
): string | null {
  const target: PaneTarget = focusedPaneOf(next).target;
  const url: string = paneTargetPath(target);
  if (!isSplittableRoute(loc.pathname)) return leave ? url : null;
  const cur: string = paneTargetHash(target) ? `${loc.pathname}${loc.search}${loc.hash}` : `${loc.pathname}${loc.search}`;
  return url === cur ? null : url;
}

/** 解析快捷键（特别是 Option/Alt+W）当前命中的工作标签 ID：
 *  分屏态优先取事件/焦点所在的可见窗格，其次取聚焦分组（看板返回空串不关闭）；
 *  单屏态或非分屏页（/new、/search、/settings）回退到当前路由对应的工作标签。 */
export function resolveShortcutActiveTabId(opts: {
  pathname: string;
  inSplitView: boolean;
  visiblePanes: readonly PaneSlot[];
  focusedPaneId: string;
  targetPaneId?: string | null;
}): string {
  if (opts.inSplitView && isSplittableRoute(opts.pathname) && opts.visiblePanes.length > 0) {
    const byTarget: PaneSlot | undefined = opts.targetPaneId
      ? opts.visiblePanes.find((p: PaneSlot) => p.id === opts.targetPaneId)
      : undefined;
    const pane: PaneSlot = byTarget
      ?? opts.visiblePanes.find((p: PaneSlot) => p.id === opts.focusedPaneId)
      ?? opts.visiblePanes[0];
    return paneTargetId(pane.target);
  }
  const routeTab: WorkTab | null = parseWorkRoute(opts.pathname);
  return routeTab ? tabId(routeTab) : '';
}

/* ---------- 视口/舞台尺寸共享态（不改标签栏 / 侧栏组件签名） ---------- */

interface SplitViewportMetrics {
  viewportWidth: number;
  stageWidth: number;
}

let viewportMetrics: SplitViewportMetrics = {
  viewportWidth: typeof window !== 'undefined' ? window.innerWidth : 1440,
  stageWidth: typeof window !== 'undefined' ? Math.max(0, window.innerWidth - 260) : 1180,
};
const viewportListeners = new Set<() => void>();

export function setSplitViewport(viewportWidth: number, stageWidth: number): void {
  if (viewportMetrics.viewportWidth === viewportWidth && viewportMetrics.stageWidth === stageWidth) return;
  viewportMetrics = { viewportWidth, stageWidth };
  viewportListeners.forEach((fn: () => void) => fn());
}

export function useSplitViewport(): SplitViewportMetrics {
  return useSyncExternalStore(
    (cb: () => void) => {
      viewportListeners.add(cb);
      return () => viewportListeners.delete(cb);
    },
    () => viewportMetrics,
    () => viewportMetrics,
  );
}

/* ---------- 侧栏 HTML5 拖向分屏舞台的跨区暂存 ---------- */

let pendingHtmlDrag: { target: PaneTarget; label: string } | null = null;

export function setPendingHtmlDrag(next: { target: PaneTarget; label: string } | null): void {
  pendingHtmlDrag = next;
}

export const getPendingHtmlDrag = (): { target: PaneTarget; label: string } | null => pendingHtmlDrag;

export interface PaneMoreCapsInput {
  kind: PaneTarget['kind'];
  hasTarget?: boolean;
  hasHeadAction?: boolean;
  hasDrawer?: boolean;
  hasNote?: boolean;
  canPin?: boolean;
  canRename?: boolean;
  canOpenProject?: boolean;
  hasFeishuUrl?: boolean;
  canNewTopic?: boolean;
  canAvatar?: boolean;
  hasProjectOps?: boolean;
  hasMembers?: boolean;
  hasSession?: boolean;
  canCopyLink?: boolean;
}

export interface PaneMoreCaps {
  showButton: boolean;
  items: readonly string[];
}

/** 分屏窗格头「⋯」更多菜单能力判定（纯函数，无 React/Hook 依赖，供组件与单测共用） */
export function paneMoreCapabilities(input: PaneMoreCapsInput): PaneMoreCaps {
  if (input.kind === 'board') return { showButton: false, items: [] };
  if (input.kind !== 'butler' && input.kind !== 'activity' && input.hasTarget === false) return { showButton: false, items: [] };
  const items: string[] = [];
  if (input.kind === 'topic') {
    if (input.hasHeadAction) items.push('headAction');
    if (input.hasDrawer) items.push('drawer');
    if (input.hasNote) items.push('note');
    if (input.canPin) items.push('pin');
    if (input.canRename) items.push('rename');
    if (input.canOpenProject) items.push('toProject');
    if (input.hasFeishuUrl) items.push('openFeishu');
    if (input.hasSession) items.push('session');
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.kind === 'project') {
    if (input.hasNote) items.push('note');
    if (input.canNewTopic) items.push('newTopic');
    if (input.canRename) items.push('rename');
    if (input.canAvatar) items.push('avatar');
    if (input.hasSession) items.push('session');
    if (input.hasProjectOps) items.push('projectOps');
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.kind === 'app' || input.kind === 'browser') {
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.kind === 'doc') {
    if (input.hasFeishuUrl) items.push('openFeishu');
    if (input.canCopyLink) items.push('copyLink');
    return { showButton: items.length > 0, items };
  }
  if (input.hasMembers) items.push('members');
  if (input.canNewTopic) items.push('newTopic');
  if (input.hasSession) items.push('session');
  if (input.canCopyLink) items.push('copyLink');
  return { showButton: items.length > 0, items };
}

/** 计算角色为 menu 的浮层菜单键盘漫游目标索引（支持 ArrowDown / ArrowUp / Home / End 循环切换） */
export function nextMenuFocusIndex(current: number, count: number, key: string): number | null {
  if (count <= 0) return null;
  if (key === 'ArrowDown') return current < 0 ? 0 : (current + 1) % count;
  if (key === 'ArrowUp') return current <= 0 ? count - 1 : current - 1;
  if (key === 'Home') return 0;
  if (key === 'End') return count - 1;
  return null;
}

export { parseWorkRoute };
