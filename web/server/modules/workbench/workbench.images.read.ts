/**
 * 页面取缩略图没命中进程内缓存时怎么查库。不带 Nest 装饰器，单测拿假库直接跑（scripts/perf-server.test.mjs）。
 *
 * 为什么：切一次会话页面同时要 7 个左右的头像、表情和聊天缩略图，冷开时一下子 30 多个。以前每个都单独查一次库，
 * 页面车道的库闸门只有 4 条（workbench.guard.ts），这批查询把同一时刻的发件、回执也挤在后面排队
 * （2026-12-12 复测：取图服务端中位 431 ms，同时在途 10 个以上时 2 秒；消息请求跟着从 0.6 秒拖到 0.84 秒）。
 *
 * - 同一个 id 同时来的只查一次，大家拿同一个结果；
 * - 不同 id 攒成一条 `id in (...)`：在查的不到 THUMB_LOOKUP_INFLIGHT 条就马上查，到了就先排着，前面一条回来时
 *   把排着的一起查（一条最多 THUMB_LOOKUP_BATCH 个）。不额外等时间，单独一张图照旧马上查；
 *   取图最多占 THUMB_LOOKUP_INFLIGHT 条库连接，闸门里剩下的留给发件、回执和快照。
 * - 这条查询算在发起它的那个请求头上（闸门排队、跑库的时间记进那个请求的 Server-Timing），同批的别的请求记 0。
 */
import { serverTiming } from './workbench.respond';
import type { StoredImage } from './workbench.thumb-cache';

export const THUMB_LOOKUP_BATCH = 64;
export const THUMB_LOOKUP_INFLIGHT = 2;

/** 库里一张图的缩略图那一行：path 只在没有 bytea 时给（先读 bytea），data 是 base64 */
export interface ThumbRow {
  id: string;
  mime: string;
  path: string | null;
  data: string | null;
  expired: boolean | null;
  exp_sec: number | null;
}

interface Waiter {
  resolve: (row: ThumbRow | null) => void;
  reject: (e: unknown) => void;
  promise: Promise<ThumbRow | null>;
}

function waiter(): Waiter {
  let resolve!: (row: ThumbRow | null) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<ThumbRow | null>((ok, fail) => {
    resolve = ok;
    reject = fail;
  });
  return { resolve, reject, promise };
}

/** 合批查缩略图行；query 拿一组 id 查库，回查到的那些行（没有的 id 不回） */
export class ThumbLookup {
  private readonly queued = new Map<string, Waiter>();
  private readonly sent = new Map<string, Promise<ThumbRow | null>>();
  private inflight = 0;
  /** 发出去几条查询、一共查了几个 id（看合批效果） */
  queries = 0;
  ids = 0;

  private readonly query: (ids: string[]) => Promise<ThumbRow[]>;
  private readonly batch: number;
  private readonly most: number;

  constructor(query: (ids: string[]) => Promise<ThumbRow[]>, batch: number = THUMB_LOOKUP_BATCH, most: number = THUMB_LOOKUP_INFLIGHT) {
    this.query = query;
    this.batch = batch;
    this.most = most;
  }

  get(id: string): Promise<ThumbRow | null> {
    const sent = this.sent.get(id) ?? this.queued.get(id)?.promise;
    if (sent) return sent;
    const w: Waiter = waiter();
    this.queued.set(id, w);
    this.flush();
    return w.promise;
  }

  private flush(): void {
    while (this.inflight < this.most && this.queued.size > 0) {
      const batch: Array<[string, Waiter]> = [];
      for (const entry of this.queued) {
        batch.push(entry);
        if (batch.length >= this.batch) break;
      }
      for (const [id, w] of batch) {
        this.queued.delete(id);
        this.sent.set(id, w.promise);
      }
      this.inflight += 1;
      this.queries += 1;
      this.ids += batch.length;
      const ids: string[] = batch.map(([id]) => id);
      this.query(ids)
        .then((rows: ThumbRow[]) => {
          const byId = new Map<string, ThumbRow>(rows.map((r: ThumbRow) => [r.id, r]));
          for (const [id, w] of batch) w.resolve(byId.get(id) ?? null);
        }, (e: unknown) => {
          for (const [, w] of batch) w.reject(e);
        })
        .finally(() => {
          for (const id of ids) this.sent.delete(id);
          this.inflight -= 1;
          this.flush();
        });
    }
  }
}

/** 取图响应的 Server-Timing：gate、db、app 三段（workbench.respond.ts），再加 img 说这次从哪拿到的 */
export function imageTiming(t0: bigint, source: StoredImage['source']): string {
  const base: string = serverTiming(t0);
  return base ? `${base}, img;desc=${source}` : `img;desc=${source}`;
}
