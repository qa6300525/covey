/* W50 UI-B5：拆离快照里的易变同步元信息（synced_at / local_synced_at / 错误计数）。
 * 背景：后台每轮轮询都会推进 synced_at，即便话题/专项/问题卡内容完全没变，也会让 React Query 认为整份快照变了，
 * 引发全站订阅 useSnapshot 的组件重渲染。
 * 做法：
 * 1. 把同步时刻与错误态收口到零依赖外部存储（useSyncExternalStore），供关心同步点的组件细粒度订阅；
 * 2. reconcileSnapshotWithSyncMeta 在比较新旧快照内容时忽略 synced_at / local_synced_at：
 *    内容完全一致时直接返回旧快照对象引用（prev === result），零全站重绘；
 * 3. 在快照对象上挂载 synced_at / local_synced_at 的可枚举动态 getter，令 Shell/Board/launch 直接读取 snap.synced_at
 *    时始终拿到最新同步时间，不误报“同步滞后”，也不必改动 Shell.tsx / Board.tsx / launch.ts。 */
import { useSyncExternalStore } from 'react';

export interface SyncMeta {
  syncedAt: string | null;
  localSyncedAt: string | null;
  lastFetchedAt: number;
  consecutiveFails: number;
  lastError: string | null;
}

const INITIAL: SyncMeta = {
  syncedAt: null,
  localSyncedAt: null,
  lastFetchedAt: 0,
  consecutiveFails: 0,
  lastError: null,
};

let state: SyncMeta = { ...INITIAL };
const listeners = new Set<() => void>();

function emit(): void {
  for (const fn of [...listeners]) fn();
}

export function getSyncMeta(): SyncMeta {
  return state;
}

export function getSyncedAt(): string | null {
  return state.syncedAt;
}

export function getLocalSyncedAt(): string | null {
  return state.localSyncedAt;
}

export function getSnapshotUpdatedAt(): number {
  return state.lastFetchedAt;
}

const SNAP_UPDATED_NOTIFY_MS = 5000;

/** 记下本页成功拉回快照的本机时刻（毫秒，按 5 秒粒度节流通知，避免高频轮询惊动订阅组件） */
export function setSnapshotUpdatedAt(at: number = Date.now()): void {
  if (!Number.isFinite(at) || at <= 0) return;
  if (state.lastFetchedAt === 0 || at - state.lastFetchedAt >= SNAP_UPDATED_NOTIFY_MS) {
    state = { ...state, lastFetchedAt: at };
    emit();
  }
}

export function setSyncedAt(v: string | null | undefined, localV?: string | null | undefined): void {
  const nextSynced: string | null = v === undefined ? state.syncedAt : v;
  const nextLocal: string | null = localV === undefined ? state.localSyncedAt : localV;
  if (nextSynced === state.syncedAt && nextLocal === state.localSyncedAt) return;
  state = { ...state, syncedAt: nextSynced, localSyncedAt: nextLocal };
  emit();
}

export function noteSyncSuccess(snap: { synced_at?: string | null; local_synced_at?: string | null } | null | undefined, now = Date.now()): void {
  const nextSynced: string | null = snap?.synced_at ?? state.syncedAt;
  const nextLocal: string | null = snap?.local_synced_at !== undefined ? (snap.local_synced_at ?? null) : (snap?.synced_at ?? state.localSyncedAt);
  if (
    state.syncedAt === nextSynced &&
    state.localSyncedAt === nextLocal &&
    state.consecutiveFails === 0 &&
    state.lastError === null &&
    now - state.lastFetchedAt < 250
  ) {
    return;
  }
  state = {
    syncedAt: nextSynced,
    localSyncedAt: nextLocal,
    lastFetchedAt: now,
    consecutiveFails: 0,
    lastError: null,
  };
  emit();
}

export function noteSyncFailure(err?: unknown): number {
  const msg: string = err instanceof Error ? err.message : err ? String(err) : '同步失败';
  const nextFails: number = state.consecutiveFails + 1;
  state = {
    ...state,
    consecutiveFails: nextFails,
    lastError: msg,
  };
  emit();
  return nextFails;
}

export function resetSyncMeta(): void {
  state = { ...INITIAL };
  emit();
}

export function subscribeSyncMeta(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

const NOOP_UNSUB = (): void => undefined;
const NOOP_SUB = (): (() => void) => NOOP_UNSUB;
const NULL_SYNCED = (): null => null;
const ZERO_UPDATED = (): number => 0;

function subscribeSyncedAtOnly(fn: () => void): () => void {
  let prev: string | null = state.syncedAt;
  return subscribeSyncMeta(() => {
    if (state.syncedAt === prev) return;
    prev = state.syncedAt;
    fn();
  });
}

function subscribeSnapshotUpdatedAtOnly(fn: () => void): () => void {
  let prev: number = state.lastFetchedAt;
  return subscribeSyncMeta(() => {
    if (state.lastFetchedAt === prev) return;
    prev = state.lastFetchedAt;
    fn();
  });
}

export function useSyncMeta(): SyncMeta {
  return useSyncExternalStore(subscribeSyncMeta, getSyncMeta, getSyncMeta);
}

/** 最后同步时刻（只有 syncedAt 变了才重画；enabled=false 时零订阅，供历史轮次复用） */
export function useSyncedAt(enabled = true): string | null {
  return useSyncExternalStore(enabled ? subscribeSyncedAtOnly : NOOP_SUB, enabled ? getSyncedAt : NULL_SYNCED, NULL_SYNCED);
}

/** 最近一次从线上成功取到快照的本机时刻（毫秒；enabled=false 时零订阅） */
export function useSnapshotUpdatedAt(enabled = true): number {
  return useSyncExternalStore(
    enabled ? subscribeSnapshotUpdatedAtOnly : NOOP_SUB,
    enabled ? getSnapshotUpdatedAt : ZERO_UPDATED,
    ZERO_UPDATED,
  );
}

const META_KEYS = new Set(['synced_at', 'local_synced_at']);

function isPlainObject(v: unknown): v is Record<string, unknown> {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false;
  const proto = Object.getPrototypeOf(v);
  return proto === Object.prototype || proto === null;
}

/** 结构共享比对（对标 TanStack Query replaceEqualDeep），顶层跳过易变元信息键 */
function replaceEqualDeepIgnoringMeta(a: unknown, b: unknown, root: boolean): unknown {
  if (a === b) return a;
  if (Array.isArray(a) && Array.isArray(b)) {
    let sameCount = 0;
    const next: unknown[] = new Array(b.length);
    for (let i = 0; i < b.length; i += 1) {
      const item = i < a.length ? replaceEqualDeepIgnoringMeta(a[i], b[i], false) : b[i];
      next[i] = item;
      if (i < a.length && item === a[i]) sameCount += 1;
    }
    return a.length === b.length && sameCount === b.length ? a : next;
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const aKeys: string[] = Object.keys(a).filter((k) => !(root && META_KEYS.has(k)));
    const bKeys: string[] = Object.keys(b).filter((k) => !(root && META_KEYS.has(k)));
    let sameCount = 0;
    const next: Record<string, unknown> = {};
    for (const k of bKeys) {
      const hasA = Object.prototype.hasOwnProperty.call(a, k);
      const val = hasA ? replaceEqualDeepIgnoringMeta(a[k], b[k], false) : b[k];
      next[k] = val;
      if (hasA && val === a[k]) sameCount += 1;
    }
    if (aKeys.length === bKeys.length && sameCount === bKeys.length) {
      return a;
    }
    return next;
  }
  return b;
}

function attachLiveMetaGetters<T extends { synced_at?: string | null; local_synced_at?: string | null }>(
  obj: T,
  fallbackSynced: string | null,
  fallbackLocal: string | null | undefined,
): T {
  const out: T = { ...obj };
  Object.defineProperty(out, 'synced_at', {
    enumerable: true,
    configurable: true,
    get: () => state.syncedAt ?? fallbackSynced,
  });
  if (fallbackLocal !== undefined || Object.prototype.hasOwnProperty.call(obj, 'local_synced_at')) {
    Object.defineProperty(out, 'local_synced_at', {
      enumerable: true,
      configurable: true,
      get: () => state.localSyncedAt ?? fallbackLocal ?? null,
    });
  }
  return out;
}

/**
 * React Query `structuralSharing` 适配器：
 * 1. 先把新快照的 synced_at / local_synced_at 写入独立 syncMeta store；
 * 2. 忽略这两个元信息字段深度比对内容：若业务字段全等则原样返回 oldData 引用（零重渲染）；
 * 3. 若内容有变则构造新快照并挂载实时 getter，令 snap.synced_at 始终读取最新同步时间。
 */
export function reconcileSnapshotWithSyncMeta<T extends { synced_at?: string | null; local_synced_at?: string | null }>(
  oldData: T | undefined,
  newData: T,
): T {
  if (!newData || typeof newData !== 'object') return newData;
  noteSyncSuccess(newData);
  const merged = oldData ? replaceEqualDeepIgnoringMeta(oldData, newData, true) : newData;
  if (oldData && merged === oldData) {
    return oldData;
  }
  return attachLiveMetaGetters(
    merged as T,
    newData.synced_at ?? null,
    newData.local_synced_at,
  );
}
