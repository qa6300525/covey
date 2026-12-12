import { memory } from './workbench.guard';

/** 热门缩略图进程内 LRU 缓存总预算（32 MiB）与单图上限（256 KiB） */
export const THUMB_CACHE_MAX_BYTES = 32 * 1024 * 1024;
export const THUMB_CACHE_ENTRY_MAX_BYTES = 256 * 1024;
/** 超过 64 KiB 的（进文件存储的大缩略图）合起来最多占 8 MiB：几张大图不会把几百个头像、表情挤出去 */
export const THUMB_CACHE_LARGE_ENTRY_BYTES = 64 * 1024;
export const THUMB_CACHE_LARGE_MAX_BYTES = 8 * 1024 * 1024;

export interface StoredImage {
  mime: string;
  data: Buffer;
  /** 实际返回的规格：当请求 full 但服务端仅有 thumb 时为 'thumb' */
  variant: 'thumb' | 'full';
  /** 这次从哪拿到的：进程内缓存、库里的 bytea、文件存储（取图响应的 Server-Timing 带上，复测时分得清命中没有） */
  source: 'memory' | 'db' | 'blob';
}

interface ThumbCacheEntry {
  mime: string;
  data: Buffer;
  expiresAtMs: number;
}

export interface ThumbCacheStats {
  count: number;
  bytes: number;
  maxBytes: number;
  largeBytes: number;
  hits: number;
  misses: number;
  evictions: number;
}

/** 进程内热门缩略图 LRU 缓存（上限 32 MiB）：内存吃紧时自动清空停写，消除重复 Postgres base64 编解码。
 *  大于 THUMB_CACHE_LARGE_ENTRY_BYTES 的另有一份小预算，超了先淘汰最久没用的大图 */
export class ThumbLruCache {
  private readonly entries = new Map<string, ThumbCacheEntry>();
  /** 大图的 id，顺序同 entries（最久没用的在前） */
  private readonly large = new Set<string>();
  private readonly maxBytes: number;
  private readonly largeMaxBytes: number;
  private totalBytes = 0;
  private largeBytes = 0;
  private hits = 0;
  private misses = 0;
  private evictions = 0;

  constructor(maxBytes: number = THUMB_CACHE_MAX_BYTES, largeMaxBytes: number = THUMB_CACHE_LARGE_MAX_BYTES) {
    this.maxBytes = maxBytes;
    this.largeMaxBytes = largeMaxBytes;
  }

  get(id: string, nowMs: number = Date.now()): StoredImage | null {
    if (memory.pressure() !== 'ok') {
      this.clear();
      this.misses += 1;
      return null;
    }
    const hit = this.entries.get(id);
    if (!hit || hit.expiresAtMs <= nowMs) {
      if (hit) this.delete(id);
      this.misses += 1;
      return null;
    }
    this.hits += 1;
    this.touch(id, hit);
    return { mime: hit.mime, data: hit.data, variant: 'thumb', source: 'memory' };
  }

  set(id: string, mime: string, data: Buffer, expiresAtMs: number, nowMs: number = Date.now()): void {
    if (memory.pressure() !== 'ok') {
      this.clear();
      return;
    }
    this.delete(id);
    const isLarge: boolean = data.length > THUMB_CACHE_LARGE_ENTRY_BYTES;
    if (!data.length || data.length > THUMB_CACHE_ENTRY_MAX_BYTES || data.length > this.maxBytes || expiresAtMs <= nowMs
      || (isLarge && data.length > this.largeMaxBytes)) {
      return;
    }
    if (isLarge) {
      while (this.largeBytes + data.length > this.largeMaxBytes) {
        const oldest = this.large.values().next().value;
        if (oldest === undefined) break;
        this.evict(oldest);
      }
    }
    while (this.totalBytes + data.length > this.maxBytes && this.entries.size > 0) {
      const oldest = this.entries.keys().next().value;
      if (oldest === undefined) break;
      this.evict(oldest);
    }
    this.entries.set(id, { mime, data, expiresAtMs });
    this.totalBytes += data.length;
    if (isLarge) {
      this.large.add(id);
      this.largeBytes += data.length;
    }
  }

  /** 查重时库里的过期时间延到了 expiresAtMs（取两者较晚的）：缓存里的这几张跟着延，不然到了原来的时刻就白白回库再查一次 */
  extend(ids: readonly string[], expiresAtMs: number): void {
    for (const id of ids) {
      const hit = this.entries.get(id);
      if (hit && hit.expiresAtMs < expiresAtMs) hit.expiresAtMs = expiresAtMs;
    }
  }

  delete(id: string): void {
    const prev = this.entries.get(id);
    if (!prev) return;
    this.entries.delete(id);
    this.totalBytes = Math.max(0, this.totalBytes - prev.data.length);
    if (this.large.delete(id)) this.largeBytes = Math.max(0, this.largeBytes - prev.data.length);
  }

  clear(): void {
    this.entries.clear();
    this.large.clear();
    this.totalBytes = 0;
    this.largeBytes = 0;
  }

  stats(): ThumbCacheStats {
    return {
      count: this.entries.size,
      bytes: this.totalBytes,
      maxBytes: this.maxBytes,
      largeBytes: this.largeBytes,
      hits: this.hits,
      misses: this.misses,
      evictions: this.evictions,
    };
  }

  private touch(id: string, hit: ThumbCacheEntry): void {
    this.entries.delete(id);
    this.entries.set(id, hit);
    if (this.large.delete(id)) this.large.add(id);
  }

  private evict(id: string): void {
    this.delete(id);
    this.evictions += 1;
  }
}
