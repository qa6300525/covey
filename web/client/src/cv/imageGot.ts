/** 取一张图的结果与缓存池（TurnImages.tsx）。
 *  - 只有真过期才是 gone：服务端推来 gone（消息之后 90 天），或网页回 410。
 *  - 网页上没有（404）是 missing，网络、文件存储这会儿取不到（429/503/5xx）是 failed：两种都写“没加载出来”、按退避稍后再取。
 *  - 图片 blob 地址按引用计数 + LRU 管理：仍挂在页面上的图绝不被容量淘汰吊销，限制同时拉取并发数并在 429/503 时遵守 Retry-After。 */
export type Got = { url: string } | 'gone' | 'missing' | 'failed';

/** 没取到时过多久自己再取（毫秒），取完这几次还不行就等用户点“再试一次” */
export const RETRY_MS: readonly number[] = [2000, 6000, 20000];

const RETRY_AFTER_MIN_MS = 500;
const RETRY_AFTER_MAX_MS = 60_000;

/** 取图失败的 HTTP 状态 → 结果：410 过期，404 网页上没有，其余（网络断、429、503、5xx）这会儿取不到 */
export function gotOf(status: number | undefined): Got {
  if (status === 410) return 'gone';
  if (status === 404) return 'missing';
  return 'failed';
}

/** 没加载出来（missing、failed）：显示“没加载出来”，能再试 */
export const notLoaded = (g: Got | null): boolean => g === 'missing' || g === 'failed';

/** 这个结果要不要记住（整页共用一份）：取到的和真过期的记住；没有、取不到的不记，下次再取 */
export const keep = (g: Got): boolean => typeof g === 'object' || g === 'gone';

/** 解析响应头里的 Retry-After（支持秒数或 HTTP 日期），无效时回退到默认等待时长 */
export function retryAfterMs(
  headers: Record<string, unknown> | undefined,
  fallbackMs: number,
  nowMs: number = Date.now(),
): number {
  if (!headers) return fallbackMs;
  const raw = headers['retry-after'] ?? headers['Retry-After'];
  if (raw === undefined || raw === null) return fallbackMs;
  const text = String(Array.isArray(raw) ? raw[0] : raw).trim();
  if (!text) return fallbackMs;
  if (/^\d+(?:\.\d+)?$/u.test(text)) {
    const ms = Math.round(Number(text) * 1000);
    if (Number.isFinite(ms)) return Math.min(RETRY_AFTER_MAX_MS, Math.max(RETRY_AFTER_MIN_MS, ms));
  }
  const ts = Date.parse(text);
  if (Number.isFinite(ts)) {
    return Math.min(RETRY_AFTER_MAX_MS, Math.max(RETRY_AFTER_MIN_MS, ts - nowMs));
  }
  return fallbackMs;
}

export interface ImageFetchResult {
  got: Got;
  retryAfterMs?: number;
  /** 请求 full 时服务端原图仍在异步补传、暂时回退返回了 thumb（不固化进长期缓存） */
  fallbackThumb?: boolean;
}

export interface ImagePoolOptions<Args extends unknown[]> {
  limit?: number;
  maxConcurrent?: number;
  fetchImage: (...args: Args) => Promise<ImageFetchResult>;
  revoke: (url: string) => void;
}

interface PoolEntry {
  key: string;
  refs: number;
  queued: boolean;
  evicted: boolean;
  url?: string;
  /** 取到并留在表里的图：重挂时同步拿来画，不先空一帧 */
  ready?: Got;
  promise: Promise<ImageFetchResult>;
  cancelQueued?: () => void;
}

export interface ImageLease {
  promise: Promise<ImageFetchResult>;
  /** 幂等归还本次 acquire 绑定的具体缓存条目引用，绝不误扣重拉后的新条目 */
  release: () => void;
}

export interface ImagePool<Args extends unknown[]> {
  acquire: (key: string, ...args: Args) => ImageLease;
  /** 表里已经取到的图（blob 地址还在），没有是 null：组件重挂时第一帧就画它，不先空一格再出图 */
  peek: (key: string) => Got | null;
  invalidate: (key: string, badUrl?: string) => void;
  stats: () => { size: number; active: number; queued: number; inFlight: number };
}

/** 带条目绑定引用计数、LRU 淘汰与并发上限的图片缓存池：绝不吊销仍挂载显示的 blob 地址 */
export function createImagePool<Args extends unknown[]>(opts: ImagePoolOptions<Args>): ImagePool<Args> {
  const limit = Math.max(1, opts.limit ?? 300);
  const maxConcurrent = Math.max(1, opts.maxConcurrent ?? 4);
  const entries = new Map<string, PoolEntry>();
  const queue: (() => void)[] = [];
  let inFlight = 0;

  const revokeEntry = (entry: PoolEntry): void => {
    if (!entry.url) return;
    const u = entry.url;
    entry.url = undefined;
    opts.revoke(u);
  };

  const prune = (): void => {
    if (entries.size <= limit) return;
    for (const [k, entry] of entries) {
      if (entries.size <= limit) break;
      if (entry.refs > 0 || entry.queued) continue;
      entries.delete(k);
      entry.evicted = true;
      revokeEntry(entry);
    }
  };

  const pump = (): void => {
    while (inFlight < maxConcurrent && queue.length > 0) {
      const start = queue.shift();
      start?.();
    }
  };

  const makeLease = (entry: PoolEntry): ImageLease => {
    let released = false;
    return {
      promise: entry.promise,
      release: (): void => {
        if (released) return;
        released = true;
        entry.refs = Math.max(0, entry.refs - 1);
        if (entry.refs === 0) {
          if (entry.queued) {
            entry.cancelQueued?.();
            return;
          }
          // 已被 invalidate 摘除的旧条目等到最后一个持有者释放时才吊销，绝不伤及仍在显示的同 key 图片
          if (entry.evicted) {
            revokeEntry(entry);
            return;
          }
          prune();
        }
      },
    };
  };

  const acquire = (key: string, ...args: Args): ImageLease => {
    const existing = entries.get(key);
    if (existing) {
      existing.refs += 1;
      // 命中缓存挪到 LRU 尾部，避免早先打开但还在看的大图被优先清理
      entries.delete(key);
      entries.set(key, existing);
      return makeLease(existing);
    }

    let resolveEntry!: (res: ImageFetchResult) => void;
    const promise = new Promise<ImageFetchResult>((resolve) => {
      resolveEntry = resolve;
    });
    const entry: PoolEntry = { key, refs: 1, queued: true, evicted: false, promise };

    const run = (): void => {
      if (!entry.queued) return;
      entry.queued = false;
      if (entry.evicted || entry.refs <= 0) {
        if (entries.get(key) === entry) entries.delete(key);
        resolveEntry({ got: 'failed' });
        return;
      }
      inFlight += 1;
      void opts
        .fetchImage(...args)
        .then((res: ImageFetchResult) => {
          const isCurrent = entries.get(key) === entry && !entry.evicted;
          if (typeof res.got === 'object') {
            if (isCurrent || entry.refs > 0) {
              // 仍在表内或已被摘除但仍有旧持有者等待渲染：挂在条目上，等引用归零后再吊销
              entry.url = res.got.url;
              entry.ready = res.got;
              // 若请求 full 拿到的是服务端临时回退的 thumb，从表内摘除使下次请求能重新拉真原图，但保留当前 lease 安全展示
              if (res.fallbackThumb && isCurrent) {
                entries.delete(key);
                entry.evicted = true;
              }
            } else {
              opts.revoke(res.got.url);
            }
          } else if (!keep(res.got) && isCurrent) {
            entries.delete(key);
          }
          resolveEntry(res);
          prune();
        })
        .catch(() => {
          if (entries.get(key) === entry) entries.delete(key);
          resolveEntry({ got: 'failed' });
        })
        .finally(() => {
          inFlight -= 1;
          pump();
        });
    };

    entry.cancelQueued = () => {
      if (!entry.queued) return;
      entry.queued = false;
      entry.evicted = true;
      const idx = queue.indexOf(run);
      if (idx >= 0) queue.splice(idx, 1);
      if (entries.get(key) === entry) entries.delete(key);
      resolveEntry({ got: 'failed' });
    };

    entries.set(key, entry);
    prune();
    queue.push(run);
    pump();
    return makeLease(entry);
  };

  const peek = (key: string): Got | null => {
    const entry: PoolEntry | undefined = entries.get(key);
    return entry && !entry.evicted && entry.url && entry.ready ? entry.ready : null;
  };

  const invalidate = (key: string, badUrl?: string): void => {
    const entry = entries.get(key);
    if (!entry) return;
    if (badUrl && entry.url && entry.url !== badUrl) return;
    if (entry.queued) {
      entry.cancelQueued?.();
      return;
    }
    entries.delete(key);
    entry.evicted = true;
    // 还有其他组件持有时只摘除不吊销，等它们释放时由 release 句柄安全吊销
    if (entry.refs <= 0) {
      revokeEntry(entry);
    }
  };

  const stats = (): { size: number; active: number; queued: number; inFlight: number } => {
    let active = 0;
    for (const entry of entries.values()) {
      if (entry.refs > 0) active += 1;
    }
    return { size: entries.size, active, queued: queue.length, inFlight };
  };

  return { acquire, peek, invalidate, stats };
}
