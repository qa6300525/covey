/** 侧栏拖拽排序、话题排序设置与本地交互偏好（专项顺序、置顶顺序、同专项子话题内顺序、四档话题排序；「最近话题」不保留拖拽冻结缓存） */
import { useSyncExternalStore } from 'react';
import type { SnapshotTopic } from '@shared/api.interface';
import { byNumberDesc, TONE_RANK, type ToneKey } from './lib';
import { compareRunningTopics, compareTopicsByRecent, selectTopicActivityAt, selectTopicView } from './topicSelectors';

export const SIDE_PROJECT_ORDER_KEY = 'covey.sideProjectOrder.v1';
export const SIDE_PIN_ORDER_KEY = 'covey.sidePinOrder.v1';
export const SIDE_TOPIC_ORDER_KEY = 'covey.sideTopicOrder.v1';
export const SIDE_TOPIC_SORT_KEY = 'covey.sideTopicSort.v1';

export type SideTopicSort = 'status' | 'recent' | 'number_desc' | 'number_asc';

export interface SideTopicSortOption {
  readonly key: SideTopicSort;
  readonly label: string;
  readonly shortLabel: string;
  readonly desc: string;
}

export const DEFAULT_SIDE_TOPIC_SORT: SideTopicSort = 'status';

export const SIDE_TOPIC_SORT_OPTIONS: readonly SideTopicSortOption[] = [
  { key: 'status', label: '状态优先', shortLabel: '状态', desc: '等你、停住、在做与未读在前' },
  { key: 'recent', label: '最近活动', shortLabel: '时间', desc: '按最后活跃时间从新到旧' },
  { key: 'number_desc', label: '编号倒序', shortLabel: '编号↓', desc: '按 T 号从大到小，位置固定' },
  { key: 'number_asc', label: '编号正序', shortLabel: '编号↑', desc: '按 T 号从小到大' },
];

export type SortableSideTopic = Pick<
  SnapshotTopic,
  'key' | 'number' | 'state' | 'unseen' | 'updated_at' | 'tone' | 'board' | 'running'
> & Partial<Pick<SnapshotTopic, 'started_at' | 'queued_jobs' | 'view'>>;

export interface SideSortContext {
  readonly stoppedKeys?: ReadonlySet<string>;
  readonly retiredStoppedKeys?: ReadonlySet<string>;
  readonly qKeys?: ReadonlySet<string>;
  readonly now?: number;
  readonly live?: boolean;
}

/** 侧栏拖拽载体（预留跨专项移入/移出与专项改名的扩展字段） */
export type SideDragItem =
  | { kind: 'project'; key: string }
  | { kind: 'topic'; key: string; zone: 'pinned' | 'project' | 'loose'; projectKey?: string };

export type DropEdge = 'before' | 'after';

export type TopicDropMode = 'reorder' | 'reparent' | 'none';

export interface TopicDropInput {
  srcKey: string;
  srcZone: 'pinned' | 'project' | 'loose';
  srcProjectKey?: string;
  srcHasProject: boolean;
  srcIsChat: boolean;
  targetKey: string;
  targetZone: 'pinned' | 'project' | 'loose';
  targetProjectKey?: string;
  canPin: boolean;
  canMoveTopic: boolean;
  canDropIntoProject: (projectKey: string) => boolean;
  /** 同专项内子话题是否允许拖拽手排（显式按时间或编号排序时关闭，避免手排与所选规则冲突） */
  canReorderProject?: boolean;
}

/**
 * 侧栏拖拽话题悬停在另一条话题行上时的真实操作判定（纯函数，避免视觉画线和松手行为打架）：
 * - 置顶区始终支持拖拽排序（reorder）；同专项内仅在允许手排时支持排序（canReorderProject !== false）；
 * - 「最近话题」不支持区内拖拽冻结顺序（返回 none），跨区拖去置顶或拖进专项照常放行；
 * - 跨专项拖到另一专项子话题行：归入目标专项（reparent）；
 * - 拖入置顶区：仅支持置顶时排序（reorder），不再无权限误画线；
 * - 已置顶项或专项子话题拖到独立话题行：按真实归属走移出专项（reparent）；取消置顶统一走图钉或右键菜单。
 */
export function topicDropMode(i: TopicDropInput): TopicDropMode {
  if (i.srcKey === i.targetKey && i.srcZone === i.targetZone) return 'none';
  if (i.srcZone === i.targetZone) {
    if (i.targetZone === 'loose') return 'none';
    if (i.targetZone === 'project') {
      if (i.srcProjectKey === i.targetProjectKey) return i.canReorderProject === false ? 'none' : 'reorder';
      return i.targetProjectKey && i.canDropIntoProject(i.targetProjectKey) ? 'reparent' : 'none';
    }
    return 'reorder';
  }
  if (i.targetZone === 'pinned') return i.canPin ? 'reorder' : 'none';
  if (i.targetZone === 'project' && i.targetProjectKey) {
    return i.canDropIntoProject(i.targetProjectKey) ? 'reparent' : 'none';
  }
  if (i.targetZone === 'loose' && i.srcHasProject && !i.srcIsChat && i.canMoveTopic) {
    return 'reparent';
  }
  return 'none';
}

export interface SideOrderState {
  projects: readonly string[];
  pins: readonly string[];
  topics: Readonly<Record<string, readonly string[]>>;
}

/**
 * 按本地保存的顺序排列条目：
 * - 默认（newFirst=false，用于置顶区）：已记录顺序的排在前面，新置顶排在末尾；
 * - newFirst=true（用于活跃专项与专项子话题）：未记录的新条目按自然优先级排在前面，防止新创建或刚活跃的条目被旧排序压到底部或折叠区。
 */
export function applySavedOrder<T>(
  items: readonly T[],
  keyOf: (item: T) => string,
  savedOrder: readonly string[] | undefined,
  options?: { newFirst?: boolean },
): T[] {
  if (!savedOrder || !savedOrder.length || items.length <= 1) return [...items];
  const newFirst: boolean = options?.newFirst === true;
  const rank = new Map<string, number>();
  savedOrder.forEach((k: string, idx: number) => {
    if (!rank.has(k)) rank.set(k, idx);
  });
  return [...items].sort((a: T, b: T) => {
    const ra: number | undefined = rank.get(keyOf(a));
    const rb: number | undefined = rank.get(keyOf(b));
    if (ra !== undefined && rb !== undefined) return ra - rb;
    if (ra !== undefined) return newFirst ? 1 : -1;
    if (rb !== undefined) return newFirst ? -1 : 1;
    return 0;
  });
}

/** 计算专项拖拽落点方向：
 *  - 拖到紧邻下一项（targetIdx === srcIdx + 1）时直接落到其后，消去上半区无操作死区；
 *  - 拖到紧邻前一项（targetIdx === srcIdx - 1）时直接落到其前，展开长组不用拖过全部子话题才换位；
 *  - 其余跨项位置按目标标题行中线分上下，鼠标落在展开子话题区归为 after。 */
export function resolveProjectDropEdge(
  visibleKeys: readonly string[],
  srcKey: string,
  targetKey: string,
  clientY: number,
  headerRect: { top: number; height: number },
): DropEdge | null {
  if (!srcKey || !targetKey || srcKey === targetKey) return null;
  const srcIdx: number = visibleKeys.indexOf(srcKey);
  const targetIdx: number = visibleKeys.indexOf(targetKey);
  if (srcIdx >= 0 && targetIdx >= 0) {
    if (targetIdx === srcIdx + 1) return 'after';
    if (targetIdx === srcIdx - 1) return 'before';
  }
  return clientY < headerRect.top + headerRect.height / 2 ? 'before' : 'after';
}

/** 把 fromKey 挪到 toKey 的 before/after 位置，返回新的唯一键顺序 */
export function reorderKeys(
  currentKeys: readonly string[],
  fromKey: string,
  toKey: string,
  edge: DropEdge,
): string[] {
  if (!fromKey || !toKey || fromKey === toKey) return [...currentKeys];
  const dedup: string[] = [];
  const seen = new Set<string>();
  for (const k of currentKeys) {
    if (!k || seen.has(k)) continue;
    seen.add(k);
    dedup.push(k);
  }
  const rest: string[] = dedup.filter((k: string) => k !== fromKey);
  const idx: number = rest.indexOf(toKey);
  if (idx < 0) return dedup;
  const insertAt: number = edge === 'after' ? idx + 1 : idx;
  rest.splice(insertAt, 0, fromKey);
  return rest;
}

/** 解析字符串数组 JSON */
export function parseKeyList(raw: string | null): string[] {
  if (!raw) return [];
  try {
    const v: unknown = JSON.parse(raw);
    if (!Array.isArray(v)) return [];
    const seen = new Set<string>();
    const out: string[] = [];
    for (const item of v) {
      if (typeof item === 'string' && item && !seen.has(item)) {
        seen.add(item);
        out.push(item);
      }
    }
    return out;
  } catch {
    return [];
  }
}

/** 解析分桶字符串数组映射（仅保留 project_key -> topic keys，自动丢弃历史遗留的 loose 冻结列表） */
export function parseTopicOrderMap(raw: string | null): Record<string, string[]> {
  if (!raw) return {};
  try {
    const v: unknown = JSON.parse(raw);
    if (!v || typeof v !== 'object' || Array.isArray(v)) return {};
    const out: Record<string, string[]> = {};
    for (const [k, arr] of Object.entries(v as Record<string, unknown>)) {
      if (!k || k === 'loose' || !Array.isArray(arr)) continue;
      const clean: string[] = arr.filter((x: unknown): x is string => typeof x === 'string' && !!x);
      if (clean.length) out[k] = clean;
    }
    return out;
  } catch {
    return {};
  }
}

/** 解析本地保存的话题排序方式，未知值一律回退默认的状态优先 */
export function parseTopicSort(raw: string | null): SideTopicSort {
  if (raw === 'status' || raw === 'recent' || raw === 'number_desc' || raw === 'number_asc') return raw;
  return DEFAULT_SIDE_TOPIC_SORT;
}

/** 取指定排序模式的展示文案元信息 */
export function sideTopicSortOption(sort: SideTopicSort): SideTopicSortOption {
  return SIDE_TOPIC_SORT_OPTIONS.find((opt: SideTopicSortOption) => opt.key === sort) ?? SIDE_TOPIC_SORT_OPTIONS[0];
}

/** 侧栏列表口径下的话题状态：统一走 topicSelectors（含待答问题与停住集合，已从看板撤下的停住话题折算为已停止） */
export function sideTopicTone(
  t: Pick<SortableSideTopic, 'key' | 'state' | 'unseen' | 'tone' | 'board'> & { view?: SnapshotTopic['view'] },
  ctx?: SideSortContext,
): ToneKey {
  return selectTopicView(t, { qKeys: ctx?.qKeys, stoppedKeys: ctx?.stoppedKeys, now: ctx?.now, live: ctx?.live }).tone;
}

/** 稳定的活跃时间戳：在做（含排队与可能卡住）取本轮稳定开始时刻或首次开工时刻，绝不回落到心跳 updated_at */
export function topicActivityAt(
  t: Pick<SortableSideTopic, 'state' | 'unseen' | 'tone' | 'updated_at' | 'running'>
    & Partial<Pick<SnapshotTopic, 'key' | 'board' | 'started_at' | 'queued_jobs' | 'view'>>,
  ctx?: SideSortContext,
): number {
  return selectTopicActivityAt(t, { qKeys: ctx?.qKeys, stoppedKeys: ctx?.stoppedKeys, now: ctx?.now, live: ctx?.live });
}

const isInFlightTone = (tone: ToneKey): boolean => tone === 'running' || tone === 'queued' || tone === 'stuck';

/** 侧栏四档排序比较器：状态优先 / 最近活动 / 编号倒序 / 编号正序 */
export function compareSideTopics(
  a: SortableSideTopic,
  b: SortableSideTopic,
  sort: SideTopicSort,
  ctx?: SideSortContext,
): number {
  const selectOpts = { qKeys: ctx?.qKeys, stoppedKeys: ctx?.stoppedKeys, now: ctx?.now, live: ctx?.live };
  if (sort === 'recent') {
    return compareTopicsByRecent(a, b, selectOpts);
  }
  if (sort === 'number_desc' || sort === 'number_asc') {
    const na: number | null = typeof a.number === 'number' && Number.isFinite(a.number) && a.number > 0 ? a.number : null;
    const nb: number | null = typeof b.number === 'number' && Number.isFinite(b.number) && b.number > 0 ? b.number : null;
    if (na !== null && nb !== null) {
      return (sort === 'number_desc' ? nb - na : na - nb) || a.key.localeCompare(b.key);
    }
    if (na !== null) return -1;
    if (nb !== null) return 1;
    return selectTopicActivityAt(b, selectOpts) - selectTopicActivityAt(a, selectOpts) || a.key.localeCompare(b.key);
  }
  const rawTa: ToneKey = sideTopicTone(a, ctx);
  const rawTb: ToneKey = sideTopicTone(b, ctx);
  const ta: ToneKey = rawTa === 'stopped' && ctx?.retiredStoppedKeys?.has(a.key) ? 'done' : rawTa;
  const tb: ToneKey = rawTb === 'stopped' && ctx?.retiredStoppedKeys?.has(b.key) ? 'done' : rawTb;
  const rankDiff: number = TONE_RANK[ta] - TONE_RANK[tb];
  if (rankDiff !== 0) return rankDiff;
  // stopped 与 stuck 同在要处理档时先排停住再排可能卡住，确保严格弱序不跨态混比
  if (ta !== tb) return ta === 'stopped' ? -1 : 1;
  if (isInFlightTone(ta)) {
    return compareRunningTopics(a, b);
  }
  return selectTopicActivityAt(b, selectOpts) - selectTopicActivityAt(a, selectOpts) || byNumberDesc(a, b);
}

/** 按选定模式排列话题列表（纯函数，不修改原数组） */
export function sortSideTopics<T extends SortableSideTopic>(
  items: readonly T[],
  sort: SideTopicSort,
  ctx?: SideSortContext,
): T[] {
  if (items.length <= 1) return [...items];
  return [...items].sort((a: T, b: T) => compareSideTopics(a, b, sort, ctx));
}

/* ---------- 运行时 store ---------- */

let orderState: SideOrderState = (() => {
  try {
    if (typeof window === 'undefined') return { projects: [], pins: [], topics: {} };
    const rawTopics: string | null = window.localStorage.getItem(SIDE_TOPIC_ORDER_KEY);
    const topics: Record<string, string[]> = parseTopicOrderMap(rawTopics);
    // 清理早期版本写入的 loose 冻结排序，避免老浏览器缓存继续把新话题压到底部
    if (rawTopics && rawTopics.includes('"loose"')) {
      if (Object.keys(topics).length) window.localStorage.setItem(SIDE_TOPIC_ORDER_KEY, JSON.stringify(topics));
      else window.localStorage.removeItem(SIDE_TOPIC_ORDER_KEY);
    }
    return {
      projects: parseKeyList(window.localStorage.getItem(SIDE_PROJECT_ORDER_KEY)),
      pins: parseKeyList(window.localStorage.getItem(SIDE_PIN_ORDER_KEY)),
      topics,
    };
  } catch {
    return { projects: [], pins: [], topics: {} };
  }
})();

const orderListeners = new Set<() => void>();

export const getSideOrder = (): SideOrderState => orderState;

export const useSideOrder = (): SideOrderState =>
  useSyncExternalStore(
    (cb: () => void) => {
      orderListeners.add(cb);
      return () => orderListeners.delete(cb);
    },
    getSideOrder,
    () => orderState,
  );

export function saveProjectOrder(keys: readonly string[]): void {
  const next: string[] = [...keys];
  orderState = { ...orderState, projects: next };
  try {
    window.localStorage.setItem(SIDE_PROJECT_ORDER_KEY, JSON.stringify(next));
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}

export function savePinOrder(keys: readonly string[]): void {
  const next: string[] = [...keys];
  orderState = { ...orderState, pins: next };
  try {
    window.localStorage.setItem(SIDE_PIN_ORDER_KEY, JSON.stringify(next));
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}

export function saveTopicOrder(bucket: string, keys: readonly string[]): void {
  if (!bucket || bucket === 'loose') return;
  const nextTopics: Record<string, readonly string[]> = { ...orderState.topics, [bucket]: [...keys] };
  orderState = { ...orderState, topics: nextTopics };
  try {
    window.localStorage.setItem(SIDE_TOPIC_ORDER_KEY, JSON.stringify(nextTopics));
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}

/** 清除所有专项子话题的本地拖拽手排顺序，恢复按排序规则自动排列 */
export function clearTopicOrders(): void {
  if (!Object.keys(orderState.topics).length) return;
  orderState = { ...orderState, topics: {} };
  try {
    window.localStorage.removeItem(SIDE_TOPIC_ORDER_KEY);
  } catch {
    /* 静默降级 */
  }
  orderListeners.forEach((fn: () => void) => fn());
}

let topicSortState: SideTopicSort = (() => {
  try {
    if (typeof window === 'undefined') return DEFAULT_SIDE_TOPIC_SORT;
    return parseTopicSort(window.localStorage.getItem(SIDE_TOPIC_SORT_KEY));
  } catch {
    return DEFAULT_SIDE_TOPIC_SORT;
  }
})();

const sortListeners = new Set<() => void>();

export const getSideTopicSort = (): SideTopicSort => topicSortState;

export const useSideTopicSort = (): SideTopicSort =>
  useSyncExternalStore(
    (cb: () => void) => {
      sortListeners.add(cb);
      return () => sortListeners.delete(cb);
    },
    getSideTopicSort,
    () => topicSortState,
  );

export function saveTopicSort(next: SideTopicSort): void {
  const valid: SideTopicSort = parseTopicSort(next);
  if (topicSortState === valid) return;
  topicSortState = valid;
  try {
    window.localStorage.setItem(SIDE_TOPIC_SORT_KEY, valid);
  } catch {
    /* 静默降级 */
  }
  sortListeners.forEach((fn: () => void) => fn());
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('storage', (e: StorageEvent) => {
    if (e.key === SIDE_PROJECT_ORDER_KEY) {
      orderState = { ...orderState, projects: parseKeyList(e.newValue) };
      orderListeners.forEach((fn: () => void) => fn());
    } else if (e.key === SIDE_PIN_ORDER_KEY) {
      orderState = { ...orderState, pins: parseKeyList(e.newValue) };
      orderListeners.forEach((fn: () => void) => fn());
    } else if (e.key === SIDE_TOPIC_ORDER_KEY) {
      orderState = { ...orderState, topics: parseTopicOrderMap(e.newValue) };
      orderListeners.forEach((fn: () => void) => fn());
    } else if (e.key === SIDE_TOPIC_SORT_KEY) {
      const valid: SideTopicSort = parseTopicSort(e.newValue);
      if (topicSortState !== valid) {
        topicSortState = valid;
        sortListeners.forEach((fn: () => void) => fn());
      }
    }
  });
}
