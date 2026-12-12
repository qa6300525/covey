import { keepPreviousData, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useSyncExternalStore } from 'react';
import type { ReportResponse, SearchResult, StatsResponse, UsageDetailResponse, UsageReportResponse, UsageResponse, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { fetchMe, fetchReport, fetchSearchResult, fetchStats, fetchSnapshot, fetchUsage, fetchUsageDetail, fetchUsageReport, type Intent, type WorkbenchMe } from '@client/src/api/workbench';
import { isSnapshotUnchanged, type SnapshotReply, type SnapshotWire } from '@shared/api.interface';
import { bootEntry, loadBootSync, siteOf, SNAP_WHO, storeNow, validBootSync, waitLateBoot, type IdbEntry, type IdbSyncMeta } from '@client/src/data/snapCache';
import {
  APP_SNAPSHOT_POLL_MS, FOREGROUND_STAGGER_MS, appRelativePathname, calibFailed, calibGotFull, calibHidden, calibOffline, calibOk, calibOnline, calibStart, calibVisible, changedProjects, changedTopicSignals, isAppsPathname, isFocusedQueryKey, isSnapshot, mergeSnapshot, pagePollMs, pickPollPage, planSnapshot, planStaggeredRefetch, revEpochConflict, shouldSkipBootSnapshotPrefetch,
  type Calib, type PollPage,
} from '@client/src/data/snapshotMerge';
import { setSyncedAt } from '@client/src/lib/syncMeta';
import { syncTopicIndex } from '@client/src/lib/topicIndex';
import { overlaySnapshot, pendingOps, type PendingOp } from '@client/src/data/pendingOps';
import { overlayPendingRoomReads } from '@client/src/cv/unread';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { isCompactSnap, markCompactSnap, subscribeCompactSnap } from '@client/src/lib/compactSnap';
import { KEEP_MS, SNAPSHOT_KEY, quietWhenHidden, ROOM_KEY, ACTIVITY_ROOM_KEY, projectKey, roomKey, turnsKey } from './query-shared';

export { FOREGROUND_STAGGER_MS, appRelativePathname, isAppsPathname, planStaggeredRefetch, shouldSkipBootSnapshotPrefetch };

/** 当前登录的人（头像用）；取不到就是 null，页面画中性图标 */
export const useMe = () =>
  useQuery<WorkbenchMe>({ queryKey: ['me'], queryFn: fetchMe, staleTime: Infinity, gcTime: Infinity, retry: 1 });

/** 快照校准的状态（上一次整份的时刻、待校准的理由、切到后台的时刻、失败次数，data/snapshotMerge.ts）和上一份响应的游标、数据版本。
 * 游标、同步时刻不放进缓存的数据里：它们每次都变，放进去的话快照没变也会让所有用它的页面每秒重画一遍
 * （数据一样时 react-query 沿用旧对象，页面不动）。同步时刻另存在 lib/syncMeta.ts，只有同步点订阅 */
let calib: Calib = calibStart();

let snapCursor: string | null = null;

let dataRev: string | null = null;

/** K7：上一份带回来的话题 key 集合哈希、开着的问题的哈希（下次增量带上，没变时服务端不再回 keys、questions） */
let keysHash: string | null = null;

let questionsHash: string | null = null;

/** 快照是不是精简版（compact=1：专项的 memory、library 没下发，进专项页另取）：可订阅，见 lib/compactSnap.ts */
export const useCompactSnap = (): boolean => useSyncExternalStore(subscribeCompactSnap, isCompactSnap, isCompactSnap);

/** 上一次从线上取到快照的时刻（一碰页面、离它 2 秒以上就补取） */
let lastSnapAt = 0;

/** 这次打开网页以后从线上取到过快照没有（预热等它）。冷启动先画的是本地缓存，缓存里的话题和专项可能早就不在了、
 * 同步时刻也是上次关页时的：删标签、找不到专项跳走、按时间亮的“多久没同步”“可能卡住”都要等它变成 true 才做 */
let snapFetched = false;

const fetchedListeners = new Set<() => void>();

const markFetched = (): void => {
  if (snapFetched) return;
  snapFetched = true;
  for (const f of fetchedListeners) f();
};

/** 快照数据等级：boot 为本地冷启缓存（仅展示，不裁剪、不跳页、不计算时间类告警）；live 为首份线上快照已落地 */
export type SnapshotTier = 'boot' | 'live';

export const snapshotTierOf = (fetched: boolean): SnapshotTier => (fetched ? 'live' : 'boot');

export const snapshotFetched = (): boolean => snapFetched;

export const snapshotTier = (): SnapshotTier => snapshotTierOf(snapFetched);

const subscribeFetched = (f: () => void): (() => void) => {
  fetchedListeners.add(f);
  return () => fetchedListeners.delete(f);
};

/** 线上快照是否已到达（可订阅）：false 时页面上的快照来自本地缓存，只能用来渲染 */
export const useSnapshotLive = (): boolean => useSyncExternalStore(subscribeFetched, snapshotFetched, snapshotFetched);

/** 当前快照数据等级（可订阅）：boot（本地缓存）/ live（线上快照已到达） */
export const useSnapshotTier = (): SnapshotTier => useSyncExternalStore(subscribeFetched, snapshotTier, snapshotTier);

/** 读取当前已确认的同步游标元信息，供 IndexedDB 持久化以支持下次冷启直接走增量快照 */
export function snapshotSyncMeta(snap: SnapshotResponse | undefined): IdbSyncMeta | null {
  if (!snapFetched || !snapCursor || !snap) return null;
  let maxVer = 0;
  for (const t of snap.topics) if (typeof t.ver === 'number' && t.ver > maxVer) maxVer = t.ver;
  for (const p of snap.projects) if (typeof p.ver === 'number' && p.ver > maxVer) maxVer = p.ver;
  for (const q of snap.questions) if (typeof q.ver === 'number' && q.ver > maxVer) maxVer = q.ver;
  return {
    cursor: snapCursor,
    dataRev,
    keysHash,
    questionsHash,
    complete: true,
    ...(maxVer > 0 ? { maxVer } : {}),
  };
}

/** 用 IndexedDB 冷启条目里的同步元信息预置增量游标（仅在尚未收到线上快照时生效，保持 boot 等级不放开 live 门控） */
export function seedBootSync(entry: IdbEntry | ReturnType<typeof bootEntry>): void {
  if (snapFetched) return;
  const sync: IdbSyncMeta | null = validBootSync(entry);
  if (!sync) return;
  snapCursor = sync.cursor;
  dataRev = sync.dataRev;
  keysHash = sync.keysHash;
  questionsHash = sync.questionsHash;
  calib = calibGotFull(calib, Date.now());
}

/** 冷启动用的本地快照：同步时刻、编号表与增量游标先用它的（入口读完本地快照、渲染之前调一次，见 client/src/index.tsx） */
export function seedBootMeta(): void {
  const boot = bootEntry();
  if (boot) {
    setSyncedAt(boot.snapshot.synced_at);
    syncTopicIndex(boot.snapshot.topics);
    // 本地缓存的就是精简快照：专项页挂上就取详情，不等首份线上快照
    if (boot.snapshot.compact === true) markCompactSnap();
    seedBootSync(boot);
  }
}

let pageUnloading = false;
const inflightSnaps = new Set<AbortController>();

interface BootPrefetch {
  since: string | null;
  rev: string | null;
  khash: string | null;
  qhash: string | null;
  ctrl: AbortController;
  promise: Promise<SnapshotReply>;
}

let bootPrefetch: BootPrefetch | null = null;
let bootUnloadHooked = false;

/** 入口首行与 primeBoot 并行起跑：同步读 localStorage 轻游标立即发出首份快照请求，消除等 IndexedDB 与 React 挂载的串行空窗 */
export function prefetchBootSnapshot(): void {
  if (bootPrefetch || snapFetched || typeof window === 'undefined') return;
  if (shouldSkipBootSnapshotPrefetch(window.location.pathname)) return;
  const store = storeNow();
  let who: string | null = null;
  try {
    who = store?.getItem(SNAP_WHO) ?? null;
  } catch {
    who = null;
  }
  // 自托管未登录过时先由登录门处理，避免冷启登录页多发一次必然 401 的快照请求
  const selfhost: boolean = typeof __SELFHOST__ !== 'undefined' && Boolean(__SELFHOST__);
  if (selfhost && !who) return;
  const sync: IdbSyncMeta | null = loadBootSync(store, siteOf(window.location));
  const since: string | null = sync?.cursor ?? null;
  const rev: string | null = sync?.dataRev ?? null;
  const khash: string | null = sync?.keysHash ?? null;
  const qhash: string | null = sync?.questionsHash ?? null;
  const ctrl = new AbortController();
  inflightSnaps.add(ctrl);
  if (!bootUnloadHooked) {
    bootUnloadHooked = true;
    window.addEventListener('pagehide', () => {
      pageUnloading = true;
      for (const c of inflightSnaps) c.abort();
      inflightSnaps.clear();
    });
  }
  const promise: Promise<SnapshotReply> = fetchSnapshot(since, { rev, khash, qhash, intent: 'user', signal: ctrl.signal });
  // 挂载兜底 catch，避免预取被丢弃或中止时产生未处理 Promise 拒绝
  void promise.catch(() => undefined).finally(() => {
    inflightSnaps.delete(ctrl);
  });
  bootPrefetch = { since, rev, khash, qhash, ctrl, promise };
}

function isAbortError(e: unknown): boolean {
  if (!e || typeof e !== 'object') return false;
  const err = e as { name?: unknown; code?: unknown };
  return err.code === 'ERR_CANCELED' || err.name === 'AbortError' || err.name === 'CanceledError';
}

/** 取快照：能带 since 就取增量并进上一份，并不进去（缓存和响应对不上或库版本代际切换）就再取一份整份；要不要整份照 planSnapshot。
 * 取失败了记下来（calibFailed：按次数退避，连着失败满 10 分钟后的那次成功取整份）。数据没变（unchanged）沿用上一份 */
export async function fetchSnapshotMerged(qc: QueryClient, intent: Intent = 'poll', signal?: AbortSignal): Promise<SnapshotResponse> {
  // 入口已凭 localStorage 轻游标并行抢跑增量快照，但 IndexedDB 读盘超过 primeBoot 150ms 门限尚未落地：
  // 在不中止在途增量请求的前提下短等 IndexedDB 读完并补种本地底稿，避免误杀预取回退全量快照
  if (bootPrefetch?.since && !qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY)) {
    const lateEntry: IdbEntry | null = await waitLateBoot(600);
    if (lateEntry && !qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY)) {
      if (lateEntry.snapshot.compact === true) markCompactSnap();
      seedBootSync(lateEntry);
      qc.setQueryData(SNAPSHOT_KEY, lateEntry.snapshot, { updatedAt: lateEntry.at });
      setSyncedAt(lateEntry.snapshot.synced_at);
      syncTopicIndex(lateEntry.snapshot.topics);
    }
  }
  const prevRev: string | null = dataRev;
  const plan = planSnapshot(snapCursor, !!qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY), calib, Date.now());
  calib = plan.next;
  const get = async (since: string | null): Promise<SnapshotReply> => {
    const pre: BootPrefetch | null = bootPrefetch;
    bootPrefetch = null;
    if (pre) {
      const sameAsk: boolean = pre.since === since && pre.rev === dataRev && pre.khash === keysHash && pre.qhash === questionsHash;
      if (sameAsk) {
        const onAbort = (): void => pre.ctrl.abort();
        if (signal?.aborted || pageUnloading) pre.ctrl.abort();
        else signal?.addEventListener('abort', onAbort, { once: true });
        try {
          const r: SnapshotReply = await pre.promise;
          if (since && isSnapshotUnchanged(r)) return r;
          if (!isSnapshot(r)) throw new Error('快照响应不完整');
          return r as SnapshotWire;
        } catch (e) {
          if (!pre.ctrl.signal.aborted && !pageUnloading && !isAbortError(e)) {
            calib = calibFailed(calib, Date.now());
          }
          throw e;
        } finally {
          signal?.removeEventListener('abort', onAbort);
        }
      }
      pre.ctrl.abort();
    }
    const ctrl = new AbortController();
    const onAbort = (): void => ctrl.abort();
    if (signal?.aborted || pageUnloading) ctrl.abort();
    else signal?.addEventListener('abort', onAbort, { once: true });
    inflightSnaps.add(ctrl);
    try {
      const r: SnapshotReply = await fetchSnapshot(since, { rev: dataRev, khash: keysHash, qhash: questionsHash, intent, signal: ctrl.signal });
      if (since && isSnapshotUnchanged(r)) return r;
      if (!isSnapshot(r)) throw new Error('快照响应不完整');
      return r as SnapshotWire;
    } catch (e) {
      if (!ctrl.signal.aborted && !pageUnloading && !isAbortError(e)) {
        calib = calibFailed(calib, Date.now());
      }
      throw e;
    } finally {
      inflightSnaps.delete(ctrl);
      signal?.removeEventListener('abort', onAbort);
    }
  };
  const got: SnapshotReply = await get(plan.since);
  const prev: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
  const keep = (r: SnapshotWire): void => {
    if (r.data_rev) dataRev = r.data_rev;
    if (r.keys_hash) keysHash = r.keys_hash;
    if (r.questions_hash) questionsHash = r.questions_hash;
    if (r.compact === true) markCompactSnap();
    lastSnapAt = Date.now();
  };
  // 数据没变（rev 命中且库代际未变）只回 { unchanged, data_rev, synced_at }：上一份和它的游标照用；冷启首包命中时同步驱动 pendingOps 收敛
  if (isSnapshotUnchanged(got)) {
    if (!revEpochConflict(prevRev, got.data_rev)) {
      dataRev = got.data_rev;
      lastSnapAt = Date.now();
      setSyncedAt(got.synced_at);
      calib = calibOk(calib);
      if (prev) pendingOps.reconcileSnapshot(prev);
      markFetched();
      if (prev) return prev;
    }
  }
  let res: SnapshotWire = isSnapshotUnchanged(got) ? (await get(null)) as SnapshotWire : got;
  const epochReset: boolean = !!(res.partial && revEpochConflict(prevRev, res.data_rev));
  snapCursor = res.cursor ?? null;
  dataRev = res.data_rev ?? null;
  keep(res);
  let full: boolean = !res.partial && !res.projects_partial;
  let out: SnapshotResponse | null = epochReset ? null : mergeSnapshot(prev, res);
  if (!out) {
    // 并不进去（增量断档、换库重置或集合哈希异常）：清空旧哈希并回退为全量轻快照
    keysHash = null;
    questionsHash = null;
    dataRev = null;
    res = (await get(null)) as SnapshotWire;
    snapCursor = res.cursor ?? null;
    dataRev = res.data_rev ?? null;
    keep(res);
    out = mergeSnapshot(undefined, res) as SnapshotResponse;
    full = true;
  }
  if (full) calib = calibGotFull(calib, Date.now());
  calib = calibOk(calib);
  markFetched();
  setSyncedAt(res.synced_at);
  // 专项有改动（增量里带回来了，或整份时 updated_at、记忆条数、文件份数变了）：开着的专项页重取一次详情（T1089 回归 B）。
  // 只失效 active 的：没开着专项页时一个请求也不发，静置流量不变
  if (isCompactSnap()) for (const k of changedProjects(prev, res)) void qc.invalidateQueries({ queryKey: projectKey(k), refetchType: 'active' }, no);
  // 分屏非聚焦空闲窗格停定时轮询：当全局快照发现对应话题/负责人/管家有新变化时，按需触发该可见窗格补拉一次
  if (prev) {
    const diff = changedTopicSignals(prev, out);
    for (const k of diff.topicKeys) void qc.invalidateQueries({ queryKey: turnsKey(k), refetchType: 'active' }, no);
    for (const pk of diff.leadProjects) void qc.invalidateQueries({ queryKey: roomKey({ scope: 'lead', project: pk }), refetchType: 'active' }, no);
    if (diff.butlerChanged) void qc.invalidateQueries({ queryKey: roomKey({ scope: 'butler' }), refetchType: 'active' }, no);
    if (diff.activityChanged) void qc.invalidateQueries({ queryKey: ACTIVITY_ROOM_KEY, refetchType: 'active' }, no);
  }
  out = overlayPendingRoomReads(out);
  const { cursor: _cursor, ...data } = out;
  // 先用原始服务端快照驱动 pendingOps 收敛，再更新编号索引；视图叠加留到 useSnapshot 读取前执行
  pendingOps.reconcileSnapshot(data);
  syncTopicIndex(data.topics);
  return { ...data, synced_at: null };
}

/* 标签页前后台、网络恢复（T876）：切到后台记下时刻；切回前台马上取一次快照和开着的话题、大厅（在后台待满 10 分钟的这次快照取整份），
 * 离线满 10 分钟后网络恢复时下一次快照取整份。用快照的组件很多，监听只挂一份：第一个挂上、最后一个卸下时摘掉。
 * 另记最近一次碰页面（按下、按键、滚轮）的时刻：静置 30 秒、没有在跑的任务时快照放慢（pollMs） */
let watchers = 0;

let unwatch: (() => void) | null = null;

let touchedAt: number = Date.now();

/** 现在在哪类页（Shell 在路由/分屏变化时告诉这里，快照按最紧急窗格分级节拍） */
let page: PollPage =
  typeof window !== 'undefined' && typeof window.location?.pathname === 'string' && isAppsPathname(window.location.pathname)
    ? 'app'
    : 'board';

export const setPollPages = (visiblePages: readonly string[]): void => {
  page = pickPollPage(visiblePages);
};

export const setPollPath = (pathname: string): void => {
  setPollPages([pathname]);
};

/** 取数一律“上一次还没回来就跳过”，不取消在途的请求（同 cv/sendOp.ts） */
const no = { cancelRefetch: false } as const;

export function watchPage(qc: QueryClient): () => void {
  watchers += 1;
  if (watchers === 1 && typeof document !== 'undefined') {
    pageUnloading = false;
    const staggerTimers = new Set<number>();
    const clearStagger = (): void => {
      for (const id of staggerTimers) window.clearTimeout(id);
      staggerTimers.clear();
    };
    const pull = (): void => {
      clearStagger();
      const skipAppSnap: boolean = page === 'app' && snapFetched && Date.now() - lastSnapAt < APP_SNAPSHOT_POLL_MS;
      if (!skipAppSnap) void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' }, no);
      const cache = typeof qc.getQueryCache === 'function' ? qc.getQueryCache() : null;
      const activeConvQueries = cache
        ? [
            ...cache.findAll({ queryKey: ['turns'], type: 'active' }),
            ...cache.findAll({ queryKey: ROOM_KEY, type: 'active' }),
          ]
        : [];
      if (activeConvQueries.length <= 1) {
        void qc.refetchQueries({ queryKey: ['turns'], type: 'active' }, no);
        void qc.refetchQueries({ queryKey: ROOM_KEY, type: 'active' }, no);
        return;
      }
      const plan = planStaggeredRefetch(activeConvQueries, (q) => isFocusedQueryKey(q.queryKey), FOREGROUND_STAGGER_MS);
      for (const step of plan) {
        if (step.delayMs <= 0) {
          void qc.refetchQueries({ queryKey: step.item.queryKey, exact: true, type: 'active' }, no);
        } else {
          const timer: number = window.setTimeout(() => {
            staggerTimers.delete(timer);
            if (document.visibilityState === 'hidden') return;
            void qc.refetchQueries({ queryKey: step.item.queryKey, exact: true, type: 'active' }, no);
          }, step.delayMs);
          staggerTimers.add(timer);
        }
      }
    };
    const onVisibility = (): void => {
      if (document.visibilityState === 'hidden') {
        clearStagger();
        calib = calibHidden(calib, Date.now());
        return;
      }
      pageUnloading = false;
      calib = calibVisible(calib, Date.now());
      touchedAt = Date.now();
      pull();
    };
    const onOnline = (): void => {
      pageUnloading = false;
      calib = calibOnline(calib, Date.now());
      void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' }, no);
    };
    const onOffline = (): void => {
      calib = calibOffline(calib, Date.now());
    };
    const onTouch = (): void => {
      pageUnloading = false;
      touchedAt = Date.now();
      // 停留在工作台插件应用页（/apps/...）时快照降频至 60 秒，交互操作不触发 2 秒补拉
      if (page === 'app') return;
      // 放慢以后一碰页面、离上次取到超过 2 秒就马上补取一次（不等那一拍）
      if (touchedAt - lastSnapAt > 2000) void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' }, no);
    };
    const onPageHide = (): void => {
      pageUnloading = true;
      for (const ctrl of inflightSnaps) ctrl.abort();
      inflightSnaps.clear();
    };
    const onPageShow = (): void => {
      pageUnloading = false;
    };
    const opts: AddEventListenerOptions = { passive: true, capture: true };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pageshow', onPageShow);
    document.addEventListener('pointerdown', onTouch, opts);
    document.addEventListener('keydown', onTouch, opts);
    document.addEventListener('wheel', onTouch, opts);
    unwatch = (): void => {
      clearStagger();
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('pageshow', onPageShow);
      document.removeEventListener('pointerdown', onTouch, opts);
      document.removeEventListener('keydown', onTouch, opts);
      document.removeEventListener('wheel', onTouch, opts);
    };
  }
  return (): void => {
    watchers -= 1;
    if (watchers === 0) {
      pageUnloading = false;
      unwatch?.();
      unwatch = null;
    }
  };
}

const anyRunning = (data: SnapshotResponse | undefined): boolean => (data?.topics ?? []).some((t: SnapshotTopic) => t.state === '在做' || t.tone === 'running');

/** 订阅会影响快照视图的生效中乐观意图（不含 say 气泡，发消息不引起侧栏/看板重绘） */
export const useSnapshotOps = (): readonly PendingOp[] =>
  useSyncExternalStore(pendingOps.subscribeSnapshot, pendingOps.snapshotOps, pendingOps.snapshotOps);

/** 直达 /apps/<plugin>/<page> 时延后首次全量 /api/snapshot 的时长（毫秒），避免阻塞应用读 IndexedDB */
export const DIRECT_APP_SNAPSHOT_DEFER_MS = 1200;

let directAppDeferred: boolean =
  typeof window !== 'undefined' && typeof window.location?.pathname === 'string' && isAppsPathname(window.location.pathname);
let directAppTimer: ReturnType<typeof setTimeout> | null = null;
const directAppListeners = new Set<() => void>();

function notifyDirectAppDefer(): void {
  for (const fn of directAppListeners) fn();
}

export function releaseDirectAppSnapshotDefer(): void {
  if (directAppTimer !== null) {
    clearTimeout(directAppTimer);
    directAppTimer = null;
  }
  if (!directAppDeferred) return;
  directAppDeferred = false;
  notifyDirectAppDefer();
}

export function isDirectAppSnapshotDeferred(): boolean {
  return directAppDeferred;
}

function subscribeDirectAppDefer(listener: () => void): () => void {
  directAppListeners.add(listener);
  if (directAppDeferred && directAppTimer === null && typeof window !== 'undefined') {
    directAppTimer = setTimeout(releaseDirectAppSnapshotDefer, DIRECT_APP_SNAPSHOT_DEFER_MS);
  }
  return () => {
    directAppListeners.delete(listener);
  };
}

export const useSnapshot = (opts: { defer?: boolean } = {}) => {
  const qc: QueryClient = useQueryClient();
  const live: boolean = usePaneActive();
  const snapOps: readonly PendingOp[] = useSnapshotOps();
  const deferred: boolean = useSyncExternalStore(
    subscribeDirectAppDefer,
    isDirectAppSnapshotDeferred,
    () => false,
  );
  useEffect(() => {
    if (opts.defer === false) releaseDirectAppSnapshotDefer();
  }, [opts.defer]);
  useEffect(() => watchPage(qc), [qc]);
  const res = useQuery<SnapshotResponse>({
    queryKey: SNAPSHOT_KEY,
    queryFn: ({ signal }) => fetchSnapshotMerged(qc, 'poll', signal),
    ...quietWhenHidden(live),
    enabled: live && !deferred,
    refetchInterval: (q): number => pagePollMs(calib, page, Date.now() - touchedAt, anyRunning(q.state.data)),
    staleTime: 500,
    gcTime: KEEP_MS,
    // 首屏本地快照（data/snapCache.ts）：冷启动先用上一次存下的画出来；更新时刻是存下的那一刻，已经过了 staleTime，所以马上照常取整份
    initialData: (): SnapshotResponse | undefined => bootEntry()?.snapshot,
    initialDataUpdatedAt: (): number | undefined => bootEntry()?.at,
  });
  const data: SnapshotResponse | undefined = useMemo(() => overlaySnapshot(res.data, snapOps), [res.data, snapOps]);
  return useMemo(() => (data === res.data ? res : { ...res, data }), [res, data]);
};

/** 编号 → 话题（正文里 T12 链到它）。Markdown 不再用它（读 lib/topicIndex.ts 的小表），留给几处要整条话题的 */
export function useTopicByNumber(): Map<number, SnapshotTopic> {
  const { data } = useSnapshot();
  const topics: SnapshotTopic[] | undefined = data?.topics;
  return useMemo(() => {
    const m = new Map<number, SnapshotTopic>();
    for (const t of topics ?? []) if (t.number !== null && t.kind === 'topic') m.set(t.number, t);
    return m;
  }, [topics]);
}

/** v68：按会话聚合的搜索（搜索页、⌘K 共用一份缓存）；换了词时上一次的请求取消 */
export const useSearchResult = (q: string) =>
  useQuery<SearchResult>({
    queryKey: ['search2', q.trim()],
    queryFn: ({ signal }) => fetchSearchResult(q.trim(), signal),
    enabled: q.trim().length > 0,
    placeholderData: keepPreviousData,
    staleTime: 10000,
  });

export const useStats = () => {
  const live: boolean = usePaneActive();
  return useQuery<StatsResponse>({ queryKey: ['stats'], queryFn: fetchStats, enabled: live, refetchInterval: 15000, staleTime: 10000, gcTime: KEEP_MS });
};

/** v26：按天的用量。Covey 每分钟推一次，这里一分钟取一次 */
export const useUsage = () => {
  const live: boolean = usePaneActive();
  return useQuery<UsageResponse | null>({ queryKey: ['usage'], queryFn: fetchUsage, enabled: live, refetchInterval: 60000, staleTime: 30000, gcTime: KEEP_MS });
};

/** 用量明细只在用量页读（几百 KB，Covey 最多 5 分钟推一次）：两分钟拉一次 */
export const useUsageDetail = () =>
  useQuery<UsageDetailResponse | null>({ queryKey: ['usage-detail'], queryFn: fetchUsageDetail, refetchInterval: 120000, staleTime: 60000, gcTime: KEEP_MS });

/** v99：用量战报六期快照与自动缓存成稿（Covey 每 15 分钟推一次）：两分钟拉一次 */
export const useUsageReport = () =>
  useQuery<UsageReportResponse | null>({ queryKey: ['usage-report'], queryFn: fetchUsageReport, refetchInterval: 120000, staleTime: 60000, gcTime: KEEP_MS });

export const useReport = (key: string, enabled = true) => {
  const live: boolean = usePaneActive();
  return useQuery<ReportResponse>({
    queryKey: ['report', key],
    queryFn: () => fetchReport(key),
    enabled: enabled && live && !!key,
    refetchInterval: 10000,
    staleTime: 5000,
    gcTime: KEEP_MS,
    placeholderData: keepPreviousData,
  });
};
