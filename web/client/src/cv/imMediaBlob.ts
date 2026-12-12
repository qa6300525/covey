/**
 * 聊天图片/头像/表情统一 blob 拉取与全局并发限流池（不改动主站 TurnImages.tsx）：
 * - 头像、官方小表情、聊天图与灯箱原图共用唯一全局并发队列（上限 6 条同时请求 /api/images）；
 * - 按优先级调度（灯箱 > 当前可见聊天 > 列表缩略图 > 悬停原图预取 > 空闲原图预取）；
 * - 空闲预取显式携带 X-Covey-Intent: prefetch 且不带长 wait，悬停与点开灯箱再带 wait=5；
 * - 显式区分 410 / 404 为 expired，提供 invalidateImBlob(id) 供回退重拉。
 */
import { useEffect, useState } from 'react';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { retryAfterMs } from './imageGot';
import type { ImMediaVariant } from './imChat';
import {
  IM_IMAGE_MAX_CONCURRENT,
  IM_FULL_WAIT_S,
  IM_BLOB_PRIO,
  buildImImageRequest,
  createImImageQueue,
  type ImBlobPriority,
  type ImBlobIntent,
  type ImPrefetchMode,
  type ImImageRequestSpec,
  type ImImageQueue,
} from './imImageQueue';

export {
  IM_IMAGE_MAX_CONCURRENT,
  IM_FULL_WAIT_S,
  IM_BLOB_PRIO,
  buildImImageRequest,
  createImImageQueue,
  type ImBlobPriority,
  type ImBlobIntent,
  type ImPrefetchMode,
  type ImImageRequestSpec,
  type ImImageQueue,
};

export interface ImBlobFetchOptions {
  priority?: ImBlobPriority;
  intent?: ImBlobIntent;
  /** 仅 variant === 'full' 时生效；空闲预取为 0（不带 wait），悬停或点开灯箱为 5 */
  waitSec?: number;
  /** 可选提前取消回调注册（仅对仍在排队尚未发出的请求生效） */
  signal?: AbortSignal;
}

export interface ImBlobState {
  status: 'idle' | 'loading' | 'ok' | 'expired' | 'error';
  url: string | null;
  httpStatus?: number;
  fallbackThumb?: boolean;
}

export type ImBlobFetchResult =
  | { ok: true; url: string; fallbackThumb?: boolean }
  | { ok: false; expired: boolean; cancelled?: boolean; status?: number; retryMs?: number };

interface BlobCacheEntry {
  url: string;
  refs: number;
  fallbackThumb?: boolean;
}

interface InflightEntry {
  promise: Promise<ImBlobFetchResult>;
  queueKey: string;
  waiters: number;
  cancelQueued: () => void;
}

const MAX_BLOBS = 320;
const IDLE_PREFETCH_TAG = 'idle_prefetch';

const globalImageQueue: ImImageQueue = createImImageQueue(IM_IMAGE_MAX_CONCURRENT);
const blobCache = new Map<string, BlobCacheEntry>();
const inflight = new Map<string, InflightEntry>();
const listeners = new Map<string, Set<() => void>>();

function cacheKeyOf(id: string, variant: ImMediaVariant): string {
  return `${id}:${variant}`;
}

function inflightKeyOf(id: string, variant: ImMediaVariant, wantWait: boolean): string {
  return `${id}:${variant}:${wantWait ? 'w' : 'nw'}`;
}

function notifyKey(key: string): void {
  const subs = listeners.get(key);
  if (!subs) return;
  for (const fn of Array.from(subs)) fn();
}

function evictOverflow(): void {
  if (blobCache.size <= MAX_BLOBS) return;
  for (const [k, entry] of Array.from(blobCache.entries())) {
    if (blobCache.size <= MAX_BLOBS) break;
    if (entry.refs > 0) continue;
    blobCache.delete(k);
    try {
      URL.revokeObjectURL(entry.url);
    } catch {
      // 忽略已吊销链接
    }
  }
}

function dropCachedKey(key: string): void {
  const existing = blobCache.get(key);
  if (existing) {
    blobCache.delete(key);
    if (existing.refs <= 0) {
      try {
        URL.revokeObjectURL(existing.url);
      } catch {
        // 忽略已吊销链接
      }
    }
  }
  for (const k of Array.from(inflight.keys())) {
    if (k.startsWith(`${key}:`)) {
      const item = inflight.get(k);
      item?.cancelQueued();
      inflight.delete(k);
    }
  }
  notifyKey(key);
}

/** 清除某个图片编号的缩略图与原图 blob 缓存（410/404 回退重传同 sha256 编号前必调） */
export function invalidateImBlob(id: string): void {
  if (!id) return;
  dropCachedKey(cacheKeyOf(id, 'thumb'));
  dropCachedKey(cacheKeyOf(id, 'full'));
}

/** 切会话或隐藏页签时取消尚在排队的空闲原图预取，给新会话让出取图并发槽 */
export function cancelQueuedImPrefetches(): number {
  return globalImageQueue.cancelByTag(IDLE_PREFETCH_TAG);
}

/** 查询当前全局取图队列占用（用于诊断与测试） */
export function getImImageQueueStats(): { active: number; queued: number; maxConcurrent: number } {
  return globalImageQueue.stats();
}

export function fetchImBlob(
  id: string,
  variant: ImMediaVariant = 'thumb',
  opts: ImBlobFetchOptions = {},
): Promise<ImBlobFetchResult> {
  const cacheKey = cacheKeyOf(id, variant);
  const hit = blobCache.get(cacheKey);
  if (hit) {
    blobCache.delete(cacheKey);
    blobCache.set(cacheKey, hit);
    return Promise.resolve({ ok: true, url: hit.url, fallbackThumb: hit.fallbackThumb });
  }

  const priority: ImBlobPriority =
    opts.priority ?? (variant === 'full' ? IM_BLOB_PRIO.LIGHTBOX : IM_BLOB_PRIO.VISIBLE_CHAT);
  const intent: ImBlobIntent | undefined =
    opts.intent
    ?? (priority === IM_BLOB_PRIO.IDLE_PREFETCH
      ? 'prefetch'
      : priority >= IM_BLOB_PRIO.VISIBLE_CHAT
        ? 'user'
        : 'poll');
  const reqSpec = buildImImageRequest(id, variant, { intent, waitSec: opts.waitSec });
  const wantWait = Boolean(reqSpec.params.wait && reqSpec.params.wait > 0);
  const fKey = inflightKeyOf(id, variant, wantWait);

  const running = inflight.get(fKey);
  if (running) {
    running.waiters += 1;
    globalImageQueue.promote(running.queueKey, priority);
    if (opts.signal) {
      const onAbort = (): void => {
        running.waiters = Math.max(0, running.waiters - 1);
        if (running.waiters === 0) running.cancelQueued();
      };
      if (opts.signal.aborted) onAbort();
      else opts.signal.addEventListener('abort', onAbort, { once: true });
    }
    return running.promise;
  }

  const tag = priority === IM_BLOB_PRIO.IDLE_PREFETCH ? IDLE_PREFETCH_TAG : undefined;
  const queued = globalImageQueue.enqueue<ImBlobFetchResult>(
    fKey,
    priority,
    () =>
      axiosForBackend({
        url: reqSpec.url,
        method: 'GET',
        params: reqSpec.params,
        ...(reqSpec.headers ? { headers: reqSpec.headers } : {}),
        responseType: 'blob',
      })
        .then((res: { data: unknown; headers?: Record<string, unknown> }) => {
          const hdrVariant = String(
            res.headers?.['x-image-variant'] ?? res.headers?.['X-Image-Variant'] ?? '',
          ).toLowerCase();
          const fallbackThumb = variant === 'full' && hdrVariant === 'thumb';
          const url = URL.createObjectURL(res.data as Blob);
          if (!fallbackThumb) {
            const prev = blobCache.get(cacheKey);
            blobCache.set(cacheKey, { url, refs: prev?.refs ?? 0, fallbackThumb: false });
            evictOverflow();
          }
          return { ok: true as const, url, fallbackThumb };
        })
        .catch((err: { response?: { status?: number; headers?: Record<string, unknown> } }) => {
          const status = err?.response?.status;
          const expired = status === 410 || status === 404;
          const retryMs = status === 429 || status === 503 ? retryAfterMs(err?.response?.headers, 2000) : 0;
          return { ok: false as const, expired, status, ...(retryMs > 0 ? { retryMs } : {}) };
        }),
    {
      tag,
      onCancel: () => ({ ok: false as const, expired: false, cancelled: true }),
    },
  );

  const entry: InflightEntry = {
    promise: queued.promise.finally(() => {
      if (inflight.get(fKey) === entry) {
        inflight.delete(fKey);
      }
    }),
    queueKey: fKey,
    waiters: 1,
    cancelQueued: queued.cancel,
  };

  if (opts.signal) {
    const onAbort = (): void => {
      entry.waiters = Math.max(0, entry.waiters - 1);
      if (entry.waiters === 0) entry.cancelQueued();
    };
    if (opts.signal.aborted) {
      onAbort();
      return entry.promise;
    }
    opts.signal.addEventListener('abort', onAbort, { once: true });
  }

  inflight.set(fKey, entry);
  return entry.promise;
}

/**
 * 灯箱原图低优先级预取：
 * - mode='idle'：带 X-Covey-Intent: prefetch、不带 wait（绝不占服务端原图长等待槽）；
 * - mode='hover'：悬停触发，带 wait=5 提前拉稳原图，真正点开秒出。
 */
export function prefetchImBlob(
  id: string | undefined,
  variant: ImMediaVariant = 'full',
  opts: { mode?: ImPrefetchMode } = {},
): void {
  if (!id) return;
  const cacheKey = cacheKeyOf(id, variant);
  if (blobCache.has(cacheKey)) return;
  const mode: ImPrefetchMode = opts.mode ?? 'idle';
  const fetchOpts: ImBlobFetchOptions =
    mode === 'hover'
      ? {
          priority: IM_BLOB_PRIO.HOVER_PREFETCH,
          intent: 'poll',
          waitSec: variant === 'full' ? IM_FULL_WAIT_S : 0,
        }
      : {
          priority: IM_BLOB_PRIO.IDLE_PREFETCH,
          intent: 'prefetch',
          waitSec: 0,
        };
  void fetchImBlob(id, variant, fetchOpts).then((res) => {
    // 预取若拿到的是服务端回退缩略图，立即吊销临时地址避免内存泄漏，不固化进原图缓存
    if (res.ok && res.fallbackThumb) {
      try {
        URL.revokeObjectURL(res.url);
      } catch {
        // 忽略
      }
    }
  });
}

/** 供头像、官方小表情、聊天气泡与灯箱读取单个图片编号：共用 6 并发队列，命中缓存 0 ms 出图 */
export function useImImageBlob(
  id: string | undefined,
  variant: ImMediaVariant = 'thumb',
  reloadNonce = 0,
  opts: { priority?: ImBlobPriority; intent?: ImBlobIntent } = {},
): ImBlobState {
  const priority = opts.priority;
  const intent = opts.intent;
  const [rev, setRev] = useState(0);
  const [state, setState] = useState<ImBlobState>(() => {
    if (!id) return { status: 'idle', url: null };
    const hit = blobCache.get(cacheKeyOf(id, variant));
    if (hit) return { status: 'ok', url: hit.url, fallbackThumb: hit.fallbackThumb };
    return { status: 'loading', url: null };
  });

  useEffect(() => {
    if (!id) return undefined;
    const key = cacheKeyOf(id, variant);
    let subs = listeners.get(key);
    if (!subs) {
      subs = new Set();
      listeners.set(key, subs);
    }
    const onBump = (): void => setRev((n) => n + 1);
    subs.add(onBump);
    return () => {
      const cur = listeners.get(key);
      if (!cur) return;
      cur.delete(onBump);
      if (cur.size === 0) listeners.delete(key);
    };
  }, [id, variant]);

  useEffect(() => {
    if (!id) {
      setState({ status: 'idle', url: null });
      return undefined;
    }
    const key = cacheKeyOf(id, variant);
    let cancelled = false;
    let leasedKey: string | null = null;
    let tempUrl: string | null = null;
    let retryTimer: number | null = null;
    const ac = typeof AbortController !== 'undefined' ? new AbortController() : null;

    const hit = blobCache.get(key);
    if (hit) {
      hit.refs += 1;
      leasedKey = key;
      setState({ status: 'ok', url: hit.url, fallbackThumb: hit.fallbackThumb });
    } else {
      setState({ status: 'loading', url: null });
      const runFetch = (attempt: number): void => {
        void fetchImBlob(id, variant, {
          priority,
          intent,
          signal: ac?.signal,
        }).then((res) => {
          if (cancelled) {
            if (res.ok && res.fallbackThumb) {
              try {
                URL.revokeObjectURL(res.url);
              } catch {
                // 忽略
              }
            }
            return;
          }
          if (res.ok) {
            if (res.fallbackThumb) {
              if (tempUrl) {
                try {
                  URL.revokeObjectURL(tempUrl);
                } catch {
                  // 忽略
                }
              }
              tempUrl = res.url;
              setState({ status: 'ok', url: res.url, fallbackThumb: true });
              if (attempt < 2) {
                retryTimer = window.setTimeout(() => runFetch(attempt + 1), 2000);
              }
            } else {
              const entry = blobCache.get(key);
              if (entry && !leasedKey) {
                entry.refs += 1;
                leasedKey = key;
              }
              setState({ status: 'ok', url: res.url, fallbackThumb: false });
            }
            return;
          }
          if ('expired' in res) {
            if (res.cancelled) return;
            if (res.expired) {
              setState({ status: 'expired', url: null, httpStatus: res.status });
            } else if (attempt < 2) {
              const waitMs = res.retryMs ?? (attempt === 0 ? 1500 : 4000);
              retryTimer = window.setTimeout(() => runFetch(attempt + 1), waitMs);
            } else {
              setState({ status: 'error', url: null, httpStatus: res.status });
            }
          }
        });
      };
      runFetch(0);
    }

    return () => {
      cancelled = true;
      ac?.abort();
      if (retryTimer !== null) window.clearTimeout(retryTimer);
      if (leasedKey) {
        const entry = blobCache.get(leasedKey);
        if (entry) {
          entry.refs = Math.max(0, entry.refs - 1);
          evictOverflow();
        }
      }
      if (tempUrl) {
        try {
          URL.revokeObjectURL(tempUrl);
        } catch {
          // 忽略
        }
      }
    };
  }, [id, intent, priority, rev, reloadNonce, variant]);

  return state;
}
