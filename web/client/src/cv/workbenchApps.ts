/**
 * 工作台多 App 管理与防膨胀五件套纯逻辑（零 React/DOM 依赖，单测见 web/scripts/im-chat.test.mjs）：
 * 1. 从 plugin:index 收集已启用插件声明的 contributes.workbench[] 条目；
 * 2. 桌面侧栏与手机轻条默认最多露前 3 个（SIDEBAR_APPS_CAP = 3），第 4 个起折进「更多应用」；
 * 3. 折叠区自动冒泡最高级角标（fail > wait > accent > neutral），选中隐藏项时自动展开；
 * 4. 顺序、展开与分段折叠偏好持久化在浏览器 localStorage（不跨设备、不入库、无环境变量开关）；
 * 5. 提供统一路由编解码与 ⌘K 快速切换检索索引。
 */
import { useSyncExternalStore } from 'react';
import type {
  PluginAuthState,
  PluginIndexData,
  PluginIndexItem,
  PluginRunStatus,
  PluginWorkbenchBadge,
  PluginWorkbenchBadgeTone,
  PluginWorkbenchEntry,
  PluginWorkbenchIcon,
  PluginWorkbenchTemplate,
} from '@shared/api.interface';
import { safeHttpsUrl } from './plugins';

/** 桌面侧栏与手机顶部轻条默认露出的最大应用个数，第 4 个起自动折叠进「更多应用」 */
export const SIDEBAR_APPS_CAP = 3;

export const WORKBENCH_APPS_ORDER_KEY = 'covey.workbenchApps.order.v1';
export const WORKBENCH_APPS_MORE_OPEN_KEY = 'covey.workbenchApps.moreOpen.v1';
export const WORKBENCH_APPS_SECTION_OPEN_KEY = 'covey.workbenchApps.sectionOpen.v1';

/** 主应用区展示的模板集合（inbox_source 由独立只读收件箱轻抽屉承载，避免重复占行） */
const WORKBENCH_APP_TEMPLATES: ReadonlySet<PluginWorkbenchTemplate> = new Set([
  'im_chat',
  'external_link',
  'list_detail',
  'dashboard',
]);

export interface WorkbenchAppItem {
  /** 稳定唯一键：<pluginId>/<entryId> */
  key: string;
  pluginId: string;
  pluginName: string;
  entryId: string;
  title: string;
  shortTitle: string;
  icon: PluginWorkbenchIcon;
  template: PluginWorkbenchTemplate;
  badgeMode: 'none' | 'dot' | 'count' | 'dot_or_count';
  capabilities: Readonly<Record<string, boolean>>;
  openExternalLabel: string;
  externalUrl: string | null;
  description: string;
  badge?: PluginWorkbenchBadge;
  dirtyRev: number;
  authState: PluginAuthState;
  authAccount: string;
  status: PluginRunStatus;
  attention: boolean;
  /** 站内路由：/apps/<pluginId>/<entryId> */
  route: string;
}

export interface BubbledAppsBadge {
  tone: PluginWorkbenchBadgeTone;
  count: number;
  summary: string;
}

export interface WorkbenchAppsPartition {
  top: WorkbenchAppItem[];
  hidden: WorkbenchAppItem[];
  activeInHidden: boolean;
  effectiveMoreOpen: boolean;
  bubbledBadge: BubbledAppsBadge | null;
}

export interface WorkbenchAppsPrefs {
  order: readonly string[];
  moreOpen: boolean;
  sectionOpen: boolean;
}

/** 构造应用稳定键（pluginId 与 entryId 均不含斜杠） */
export function appItemKey(pluginId: string, entryId: string): string {
  return `${pluginId}/${entryId}`;
}

/** 拆分应用稳定键 */
export function parseAppItemKey(key: string): { pluginId: string; entryId: string } | null {
  const idx: number = key.indexOf('/');
  if (idx <= 0 || idx >= key.length - 1) return null;
  const pluginId: string = key.slice(0, idx);
  const entryId: string = key.slice(idx + 1);
  if (!pluginId || !entryId || entryId.includes('/')) return null;
  return { pluginId, entryId };
}

/** 构造工作台应用路由 */
export function appRoutePath(pluginId: string, entryId: string): string {
  return `/apps/${encodeURIComponent(pluginId)}/${encodeURIComponent(entryId)}`;
}

/** 解析工作台应用路由 `/apps/:pluginId/:entryId` */
export function parseAppRoute(pathname: string): { pluginId: string; entryId: string; key: string } | null {
  const clean: string = pathname.split(/[?#]/u)[0] || '';
  const m: RegExpMatchArray | null = /^\/apps\/([^/]+)\/([^/]+)(?:\/|$)/u.exec(clean);
  if (!m) return null;
  try {
    const pluginId: string = decodeURIComponent(m[1]);
    const entryId: string = decodeURIComponent(m[2]);
    if (!pluginId || !entryId || pluginId.includes('/') || entryId.includes('/')) return null;
    return { pluginId, entryId, key: appItemKey(pluginId, entryId) };
  } catch {
    return null;
  }
}

/** 从 plugin:index 收集已启用插件的工作台应用列表 */
export function collectWorkbenchApps(
  index: PluginIndexData | null | undefined,
  opts: { includeInboxSource?: boolean } = {},
): WorkbenchAppItem[] {
  if (!index?.items?.length) return [];
  const out: WorkbenchAppItem[] = [];
  const seen = new Set<string>();
  for (const plugin of index.items) {
    if (!plugin.enabled || !Array.isArray(plugin.workbench) || !plugin.workbench.length) continue;
    for (const entry of plugin.workbench) {
      if (!entry || typeof entry.entry_id !== 'string' || !entry.entry_id) continue;
      if (!opts.includeInboxSource && !WORKBENCH_APP_TEMPLATES.has(entry.template)) continue;
      const key: string = appItemKey(plugin.id, entry.entry_id);
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(buildAppItem(plugin, entry, key));
    }
  }
  return out;
}

/** 按 pluginId + entryId 精确查找工作台条目（包含 inbox_source，用于直达路由兜底） */
export function findWorkbenchApp(
  index: PluginIndexData | null | undefined,
  pluginId: string,
  entryId: string,
): WorkbenchAppItem | null {
  if (!pluginId || !entryId) return null;
  const all: WorkbenchAppItem[] = collectWorkbenchApps(index, { includeInboxSource: true });
  return all.find((a: WorkbenchAppItem) => a.pluginId === pluginId && a.entryId === entryId) ?? null;
}

function buildAppItem(plugin: PluginIndexItem, entry: PluginWorkbenchEntry, key: string): WorkbenchAppItem {
  const title: string = String(entry.title || plugin.name || entry.entry_id).trim();
  const shortTitle: string = String(entry.short_title || title).trim();
  const badge: PluginWorkbenchBadge | undefined = normalizeBadge(entry.badge);
  return {
    key,
    pluginId: plugin.id,
    pluginName: plugin.name,
    entryId: entry.entry_id,
    title,
    shortTitle,
    icon: entry.icon || 'layout-grid',
    template: entry.template,
    badgeMode: entry.badge_mode ?? 'dot_or_count',
    capabilities: entry.capabilities && typeof entry.capabilities === 'object' ? { ...entry.capabilities } : {},
    openExternalLabel: String(entry.open_external_label || '在原应用打开').trim(),
    externalUrl: safeHttpsUrl(entry.external_url),
    description: String(entry.description || plugin.summary || '').trim(),
    ...(badge ? { badge } : {}),
    dirtyRev: typeof entry.dirty_rev === 'number' && Number.isFinite(entry.dirty_rev) ? entry.dirty_rev : 0,
    authState: plugin.auth_state,
    authAccount: typeof plugin.auth_account === 'string' ? plugin.auth_account.trim() : '',
    status: plugin.status,
    attention: Boolean(plugin.attention),
    route: appRoutePath(plugin.id, entry.entry_id),
  };
}

function normalizeBadge(raw: PluginWorkbenchBadge | undefined): PluginWorkbenchBadge | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const text: string = typeof raw.text === 'string' ? raw.text.trim().slice(0, 8) : '';
  const tone: PluginWorkbenchBadgeTone | undefined =
    raw.tone === 'fail' || raw.tone === 'wait' || raw.tone === 'accent' || raw.tone === 'neutral'
      ? raw.tone
      : undefined;
  if (!text && !tone) return undefined;
  return { ...(text ? { text } : {}), ...(tone ? { tone } : {}) };
}

/** 角标严重度排序：fail(4) > wait(3) > accent(2) > neutral(1) > none(0) */
export function badgeTonePriority(tone: PluginWorkbenchBadgeTone | undefined): number {
  if (tone === 'fail') return 4;
  if (tone === 'wait') return 3;
  if (tone === 'accent') return 2;
  if (tone === 'neutral') return 1;
  return 0;
}

/** 计算单个应用的有效展示角标（遵循 badge_mode） */
export function resolveAppBadge(app: Pick<WorkbenchAppItem, 'badge' | 'badgeMode'>): {
  kind: 'count' | 'dot';
  text: string;
  tone: PluginWorkbenchBadgeTone;
} | null {
  if (app.badgeMode === 'none' || !app.badge) return null;
  const tone: PluginWorkbenchBadgeTone = app.badge.tone ?? 'neutral';
  const text: string = (app.badge.text ?? '').trim();
  if (app.badgeMode === 'dot') {
    return { kind: 'dot', text: '', tone };
  }
  if (app.badgeMode === 'count') {
    return text ? { kind: 'count', text, tone } : null;
  }
  return text ? { kind: 'count', text, tone } : { kind: 'dot', text: '', tone };
}

/** 聚合折叠区最高级角标：冒泡优先级 fail > wait > accent > neutral，并给出可读摘要 */
export function bubbleHiddenBadge(hidden: readonly WorkbenchAppItem[]): BubbledAppsBadge | null {
  let bestTone: PluginWorkbenchBadgeTone | null = null;
  let bestRank = 0;
  let count = 0;
  const parts: string[] = [];
  for (const app of hidden) {
    const resolved = resolveAppBadge(app);
    if (!resolved) continue;
    count += 1;
    const rank: number = badgeTonePriority(resolved.tone);
    if (rank > bestRank) {
      bestRank = rank;
      bestTone = resolved.tone;
    }
    parts.push(resolved.text ? `${app.shortTitle} ${resolved.text}` : `${app.shortTitle} 有新动态`);
  }
  if (!bestTone || count === 0) return null;
  return {
    tone: bestTone,
    count,
    summary: parts.slice(0, 3).join(' · ') + (parts.length > 3 ? ` 等 ${parts.length} 项` : ''),
  };
}

/** 应用浏览器本地保存的自定义顺序：先排本地记录中仍存在的项，新增项按原顺序补在末尾 */
export function orderWorkbenchApps(
  apps: readonly WorkbenchAppItem[],
  savedOrder: readonly string[],
): WorkbenchAppItem[] {
  if (apps.length <= 1 || !savedOrder.length) return [...apps];
  const byKey = new Map<string, WorkbenchAppItem>(apps.map((a: WorkbenchAppItem) => [a.key, a]));
  const out: WorkbenchAppItem[] = [];
  const used = new Set<string>();
  for (const k of savedOrder) {
    const hit: WorkbenchAppItem | undefined = byKey.get(k);
    if (hit && !used.has(k)) {
      used.add(k);
      out.push(hit);
    }
  }
  for (const a of apps) {
    if (!used.has(a.key)) {
      used.add(a.key);
      out.push(a);
    }
  }
  return out;
}

/** 调整单个应用在本地排序中的位置（上移 / 下移 / 置顶） */
export function moveWorkbenchAppOrder(
  currentKeys: readonly string[],
  targetKey: string,
  action: 'up' | 'down' | 'top',
): string[] {
  const idx: number = currentKeys.indexOf(targetKey);
  if (idx < 0 || currentKeys.length < 2) return [...currentKeys];
  const next: string[] = [...currentKeys];
  if (action === 'top') {
    if (idx === 0) return next;
    next.splice(idx, 1);
    next.unshift(targetKey);
    return next;
  }
  const delta: number = action === 'up' ? -1 : 1;
  const swapIdx: number = idx + delta;
  if (swapIdx < 0 || swapIdx >= next.length) return next;
  [next[idx], next[swapIdx]] = [next[swapIdx], next[idx]];
  return next;
}

/** 防膨胀分片：前 cap 个常驻露出，第 cap+1 个起折进「更多应用」并冒泡最高级角标，选中隐藏项自动展开 */
export function partitionWorkbenchApps(
  apps: readonly WorkbenchAppItem[],
  activeKey: string,
  moreOpen: boolean,
  cap: number = SIDEBAR_APPS_CAP,
): WorkbenchAppsPartition {
  const safeCap: number = Math.max(1, Math.floor(cap));
  const top: WorkbenchAppItem[] = apps.slice(0, safeCap);
  const hidden: WorkbenchAppItem[] = apps.slice(safeCap);
  const activeInHidden: boolean = Boolean(activeKey) && hidden.some((a: WorkbenchAppItem) => a.key === activeKey);
  const effectiveMoreOpen: boolean = hidden.length > 0 && (moreOpen || activeInHidden);
  const bubbledBadge: BubbledAppsBadge | null = hidden.length > 0 ? bubbleHiddenBadge(hidden) : null;
  return { top, hidden, activeInHidden, effectiveMoreOpen, bubbledBadge };
}

/** 供 ⌘K 搜索过滤已入驻工作台应用 */
export function matchWorkbenchApps(
  apps: readonly WorkbenchAppItem[],
  terms: readonly { text: string; code?: boolean; number?: number | null }[],
): WorkbenchAppItem[] {
  if (!apps.length) return [];
  if (!terms.length) return [...apps];
  if (terms.some((t) => t.code)) return [];
  return apps.filter((a: WorkbenchAppItem) => {
    const tplWords: string =
      a.template === 'im_chat' ? '聊天 消息 会话 im chat'
      : a.template === 'external_link' ? '外链 链接 link'
      : a.template === 'list_detail' ? '列表 详情 list'
      : '看板 仪表盘 dashboard';
    const hay: string = `${a.title} ${a.shortTitle} ${a.pluginName} ${a.pluginId} ${a.entryId} ${a.description} ${tplWords}`.toLowerCase();
    return terms.every((t) => hay.includes(t.text));
  });
}

/* ---------- 浏览器 localStorage 偏好 Store ---------- */

function parseStoredOrder(raw: string | null): string[] {
  if (!raw) return [];
  try {
    const arr: unknown = JSON.parse(raw);
    if (!Array.isArray(arr)) return [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const x of arr) {
      if (typeof x === 'string' && parseAppItemKey(x) && !seen.has(x)) {
        seen.add(x);
        out.push(x);
      }
    }
    return out;
  } catch {
    return [];
  }
}

function readInitialPrefs(): WorkbenchAppsPrefs {
  if (typeof window === 'undefined') {
    return { order: [], moreOpen: false, sectionOpen: true };
  }
  try {
    const order: string[] = parseStoredOrder(window.localStorage.getItem(WORKBENCH_APPS_ORDER_KEY));
    const moreOpen: boolean = window.localStorage.getItem(WORKBENCH_APPS_MORE_OPEN_KEY) === '1';
    const sectionOpen: boolean = window.localStorage.getItem(WORKBENCH_APPS_SECTION_OPEN_KEY) !== '0';
    return { order, moreOpen, sectionOpen };
  } catch {
    return { order: [], moreOpen: false, sectionOpen: true };
  }
}

let prefsState: WorkbenchAppsPrefs = readInitialPrefs();
const prefsListeners = new Set<() => void>();

function commitPrefs(next: WorkbenchAppsPrefs): void {
  prefsState = next;
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(WORKBENCH_APPS_ORDER_KEY, JSON.stringify(next.order));
      window.localStorage.setItem(WORKBENCH_APPS_MORE_OPEN_KEY, next.moreOpen ? '1' : '0');
      window.localStorage.setItem(WORKBENCH_APPS_SECTION_OPEN_KEY, next.sectionOpen ? '1' : '0');
    } catch {
      /* 存储受限时静默降级 */
    }
  }
  prefsListeners.forEach((fn: () => void) => fn());
}

export function saveWorkbenchAppsOrder(order: readonly string[]): void {
  commitPrefs({ ...prefsState, order: [...order] });
}

export function resetWorkbenchAppsOrder(): void {
  commitPrefs({ ...prefsState, order: [] });
}

export function setWorkbenchAppsMoreOpen(open: boolean): void {
  if (prefsState.moreOpen === open) return;
  commitPrefs({ ...prefsState, moreOpen: open });
}

export function setWorkbenchAppsSectionOpen(open: boolean): void {
  if (prefsState.sectionOpen === open) return;
  commitPrefs({ ...prefsState, sectionOpen: open });
}

/** 侧栏红点乐观消零的短窗口保护时长（毫秒）：覆盖插件与页面快照同步空窗，防定时轮询把刚消红点闪回旧数 */
export const BADGE_OPTIMISTIC_FLOOR_MS = 15_000;

export interface BadgeOptimisticPendingOp {
  opId: string;
  deltaUnmuted: number;
  appliedNumericDelta: number;
  baseDirtyRev: number;
  createdAt: number;
}

export interface BadgeOptimisticConfirmed {
  total: number;
  hasBadge: boolean;
  badge?: PluginWorkbenchBadge | null;
  baseDirtyRev: number;
  confirmedAt: number;
  expiresAt: number;
}

export interface BadgeOptimisticEntry {
  pendingOps: Map<string, BadgeOptimisticPendingOp>;
  confirmed?: BadgeOptimisticConfirmed;
}

export type BadgeOptimisticStore = Map<string, BadgeOptimisticEntry>;

/** 判断角标是否为无数字的纯圆点（如仅红点提醒），本地数字归零时不得误删 */
export function isDotOnlyBadge(badge: PluginWorkbenchBadge | undefined | null): boolean {
  if (!badge) return false;
  return !(badge.text ?? '').trim() && Boolean(badge.tone);
}

/** 按精确总数、显式 badge 或增量差值更新单个工作台入口角标（不误删纯红点、不让 99+ 用分页子集暴跌） */
export function patchWorkbenchEntryBadge(
  wbEntry: PluginWorkbenchEntry,
  opts: {
    exactTotal?: number;
    hasBadge?: boolean;
    badge?: PluginWorkbenchBadge | null;
    deltaUnmuted?: number;
    restoreDelta?: number;
    knownExactTotal?: number;
  },
): { entry: PluginWorkbenchEntry; changed: boolean; appliedNumericDelta: number } {
  const curBadge = wbEntry.badge;
  const curText: string = (curBadge?.text ?? '').trim();
  const curIsNum: boolean = /^\d+$/u.test(curText);
  const curIsDot: boolean = isDotOnlyBadge(curBadge);

  if (opts.hasBadge) {
    if (!opts.badge) {
      if (!curBadge) return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
      const { badge: _dropped, ...rest } = wbEntry;
      return { entry: rest, changed: true, appliedNumericDelta: 0 };
    }
    const nextBadge = normalizeBadge(opts.badge);
    if (!nextBadge) {
      if (!curBadge) return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
      const { badge: _dropped, ...rest } = wbEntry;
      return { entry: rest, changed: true, appliedNumericDelta: 0 };
    }
    if (curBadge?.text === nextBadge.text && curBadge?.tone === nextBadge.tone) {
      return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
    }
    return { entry: { ...wbEntry, badge: nextBadge }, changed: true, appliedNumericDelta: 0 };
  }

  if (typeof opts.exactTotal === 'number' && Number.isFinite(opts.exactTotal)) {
    const nextTotal: number = Math.max(0, Math.floor(opts.exactTotal));
    if (nextTotal <= 0) {
      // 后端原本是纯红点且未显式返回 badge: null 时，不误删纯红点
      if (curIsDot || !curBadge) {
        return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
      }
      const { badge: _dropped, ...rest } = wbEntry;
      return { entry: rest, changed: true, appliedNumericDelta: 0 };
    }
    const nextText: string = nextTotal > 99 ? '99+' : String(nextTotal);
    const nextTone: PluginWorkbenchBadgeTone = curBadge?.tone ?? 'fail';
    if (curBadge?.text === nextText && curBadge?.tone === nextTone) {
      return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
    }
    return {
      entry: { ...wbEntry, badge: { text: nextText, tone: nextTone } },
      changed: true,
      appliedNumericDelta: 0,
    };
  }

  if (typeof opts.deltaUnmuted === 'number' && opts.deltaUnmuted > 0) {
    const delta: number = Math.floor(opts.deltaUnmuted);
    if (curIsDot) {
      return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
    }
    let baseNum: number | null = null;
    if (curIsNum) {
      baseNum = Number(curText);
    } else if (typeof opts.knownExactTotal === 'number' && Number.isFinite(opts.knownExactTotal) && opts.knownExactTotal > 0) {
      baseNum = Math.floor(opts.knownExactTotal);
    }
    // 当前为 99+ 且没有全量准确总数时保持 99+ 不变，绝不用局部列表子集重算导致暴跌闪烁
    if (baseNum === null) {
      return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
    }
    const nextTotal: number = Math.max(0, baseNum - delta);
    const applied: number = Math.max(0, baseNum - nextTotal);
    if (nextTotal <= 0) {
      const { badge: _dropped, ...rest } = wbEntry;
      return { entry: rest, changed: Boolean(curBadge), appliedNumericDelta: applied };
    }
    const nextText: string = nextTotal > 99 ? '99+' : String(nextTotal);
    const nextTone: PluginWorkbenchBadgeTone = curBadge?.tone ?? 'fail';
    return {
      entry: { ...wbEntry, badge: { text: nextText, tone: nextTone } },
      changed: curBadge?.text !== nextText || curBadge?.tone !== nextTone,
      appliedNumericDelta: applied,
    };
  }

  if (typeof opts.restoreDelta === 'number' && opts.restoreDelta > 0) {
    const add: number = Math.floor(opts.restoreDelta);
    if (curText === '99+') {
      return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
    }
    if (curIsDot) {
      return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
    }
    const baseNum: number = curIsNum ? Number(curText) : 0;
    const nextTotal: number = baseNum + add;
    const nextText: string = nextTotal > 99 ? '99+' : String(nextTotal);
    const nextTone: PluginWorkbenchBadgeTone = curBadge?.tone ?? 'fail';
    return {
      entry: { ...wbEntry, badge: { text: nextText, tone: nextTone } },
      changed: true,
      appliedNumericDelta: 0,
    };
  }

  return { entry: wbEntry, changed: false, appliedNumericDelta: 0 };
}

function pruneBadgeFloorEntry(entry: BadgeOptimisticEntry, nowMs: number): boolean {
  for (const [id, op] of entry.pendingOps.entries()) {
    if (nowMs - op.createdAt > BADGE_OPTIMISTIC_FLOOR_MS) {
      entry.pendingOps.delete(id);
    }
  }
  if (entry.confirmed && entry.confirmed.expiresAt <= nowMs) {
    entry.confirmed = undefined;
  }
  return entry.pendingOps.size > 0 || entry.confirmed !== undefined;
}

/** 登记一次在途消红点乐观扣减（按 opId 独立跟踪，支持多会话并发） */
export function registerBadgeOptimisticDelta(
  store: BadgeOptimisticStore,
  appKey: string,
  op: Omit<BadgeOptimisticPendingOp, 'createdAt'>,
  nowMs: number = Date.now(),
): void {
  let entry = store.get(appKey);
  if (!entry) {
    entry = { pendingOps: new Map() };
    store.set(appKey, entry);
  }
  pruneBadgeFloorEntry(entry, nowMs);
  entry.pendingOps.set(op.opId, { ...op, createdAt: nowMs });
}

/** 确认某次消红点操作成功并建立短窗口确认上限，同时保留其余仍在途的并发会话扣减 */
export function confirmBadgeOptimisticOp(
  store: BadgeOptimisticStore,
  appKey: string,
  opId: string,
  opts: {
    exactTotal?: number;
    hasBadge?: boolean;
    badge?: PluginWorkbenchBadge | null;
    baseDirtyRev: number;
  },
  nowMs: number = Date.now(),
): { otherPendingDelta: number } {
  let entry = store.get(appKey);
  if (!entry) {
    entry = { pendingOps: new Map() };
    store.set(appKey, entry);
  }
  entry.pendingOps.delete(opId);
  pruneBadgeFloorEntry(entry, nowMs);
  let otherPendingDelta = 0;
  for (const op of entry.pendingOps.values()) {
    otherPendingDelta += Math.max(0, op.deltaUnmuted);
  }
  if (opts.hasBadge || (typeof opts.exactTotal === 'number' && Number.isFinite(opts.exactTotal))) {
    entry.confirmed = {
      total: typeof opts.exactTotal === 'number' && Number.isFinite(opts.exactTotal) ? Math.max(0, Math.floor(opts.exactTotal)) : 0,
      hasBadge: Boolean(opts.hasBadge),
      ...(opts.hasBadge ? { badge: opts.badge ?? null } : {}),
      baseDirtyRev: opts.baseDirtyRev,
      confirmedAt: nowMs,
      expiresAt: nowMs + BADGE_OPTIMISTIC_FLOOR_MS,
    };
  } else if (!pruneBadgeFloorEntry(entry, nowMs)) {
    store.delete(appKey);
  }
  return { otherPendingDelta };
}

/** 撤销单次失败的消红点操作，只返回这一条实际扣减过的数字差值，不影响同应用并发成功的其他会话 */
export function rollbackBadgeOptimisticOp(
  store: BadgeOptimisticStore,
  appKey: string,
  opId: string,
  nowMs: number = Date.now(),
): number {
  const entry = store.get(appKey);
  if (!entry) return 0;
  const hit = entry.pendingOps.get(opId);
  entry.pendingOps.delete(opId);
  if (!pruneBadgeFloorEntry(entry, nowMs)) {
    store.delete(appKey);
  }
  return hit ? hit.appliedNumericDelta : 0;
}

/** 对拉回的 plugin:index 数据应用短窗口侧栏红点乐观地板，防止旧快照轮询把刚消红点闪回 */
export function applyBadgeOptimisticFloors(
  index: PluginIndexData,
  store: BadgeOptimisticStore,
  nowMs: number = Date.now(),
): PluginIndexData {
  if (!store.size || !Array.isArray(index.items) || !index.items.length) return index;
  let anyChanged = false;
  const nextItems = index.items.map((item: PluginIndexItem) => {
    if (!Array.isArray(item.workbench) || !item.workbench.length) return item;
    let itemChanged = false;
    const nextWb = item.workbench.map((wbEntry: PluginWorkbenchEntry) => {
      const key: string = appItemKey(item.id, wbEntry.entry_id);
      const floor = store.get(key);
      if (!floor) return wbEntry;
      if (!pruneBadgeFloorEntry(floor, nowMs)) {
        store.delete(key);
        return wbEntry;
      }
      let curEntry: PluginWorkbenchEntry = wbEntry;
      const serverDirtyRev: number = typeof wbEntry.dirty_rev === 'number' && Number.isFinite(wbEntry.dirty_rev) ? wbEntry.dirty_rev : 0;
      const serverText: string = (wbEntry.badge?.text ?? '').trim();
      const serverNum: number | null = /^\d+$/u.test(serverText) ? Number(serverText) : null;

      let confirmedAppliedAt = 0;
      if (floor.confirmed) {
        if (serverDirtyRev > floor.confirmed.baseDirtyRev) {
          // 服务端已推来更新版本（新消息或最新对账），释放旧确认上限
          floor.confirmed = undefined;
        } else if (floor.confirmed.hasBadge) {
          const patched = patchWorkbenchEntryBadge(curEntry, { hasBadge: true, badge: floor.confirmed.badge ?? null });
          curEntry = patched.entry;
          if (patched.changed) itemChanged = true;
          confirmedAppliedAt = floor.confirmed.confirmedAt;
        } else {
          const serverCaughtUp: boolean =
            (serverNum !== null && serverNum <= floor.confirmed.total)
            || (!wbEntry.badge && floor.confirmed.total === 0);
          if (serverCaughtUp) {
            floor.confirmed = undefined;
          } else if (
            !isDotOnlyBadge(wbEntry.badge)
            && ((serverNum !== null && serverNum > floor.confirmed.total) || (serverText === '99+' && floor.confirmed.total <= 99))
          ) {
            const patched = patchWorkbenchEntryBadge(curEntry, { exactTotal: floor.confirmed.total });
            curEntry = patched.entry;
            if (patched.changed) itemChanged = true;
            confirmedAppliedAt = floor.confirmed.confirmedAt;
          }
        }
      }

      let pendingDelta = 0;
      for (const op of floor.pendingOps.values()) {
        if (confirmedAppliedAt > 0 && op.createdAt <= confirmedAppliedAt) continue;
        pendingDelta += Math.max(0, op.deltaUnmuted);
      }
      if (pendingDelta > 0) {
        const patched = patchWorkbenchEntryBadge(curEntry, { deltaUnmuted: pendingDelta });
        curEntry = patched.entry;
        if (patched.changed) itemChanged = true;
      }

      if (!floor.confirmed && floor.pendingOps.size === 0) {
        store.delete(key);
      }
      return curEntry;
    });
    if (!itemChanged) return item;
    anyChanged = true;
    return { ...item, workbench: nextWb };
  });
  return anyChanged ? { ...index, items: nextItems } : index;
}

/** 共享的进程内侧栏角标乐观地板表（供 useImChat 与 usePluginsIndex 协同防闪回） */
export const badgeOptimisticFloors: BadgeOptimisticStore = new Map();

export function useWorkbenchAppsPrefs(): WorkbenchAppsPrefs {
  return useSyncExternalStore(
    (cb: () => void) => {
      prefsListeners.add(cb);
      return () => prefsListeners.delete(cb);
    },
    () => prefsState,
    () => prefsState,
  );
}
