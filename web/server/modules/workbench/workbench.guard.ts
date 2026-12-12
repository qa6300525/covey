/**
 * 内存水位和库连接的保护（T876）。纯逻辑，不带 Nest 装饰器，单测直接导入（scripts/perf-server.test.mjs）。
 *
 * 为什么要：妙搭 FaaS 一个实例 1 GiB 内存，平台却给 Node 设了 --max-old-space-size=3072：堆涨过 1 GiB 时是整个实例被 cgroup 杀掉，
 * 不是 V8 先回收。平台不让改 NODE_OPTIONS 时（或改了也没生效），只能应用自己看水位让路；平台包的连接池只有 7 条（单集群最多 15 条，
 * 换令牌时会翻倍），一次整份快照就并发 7 条查询，几个标签页加上 Covey 一批 500 条的写入能把池占满，Covey 的推送和回执排在后面。
 *
 * - pressure()：常驻内存占容器上限（读不到就用 V8 堆上限）的比例，≥ HIGH 是 high、≥ CRITICAL 是 critical，最多每秒读一次。
 *   high：不再挂起等待（取件、回执马上按库里的返回），新附件和图片先回 503 让对方稍后重传；critical：页面的取数也回 503，
 *   只留 Covey 的推送、回执和取件（它们让页面有新状态，又都是小请求）。
 * - Gate：库查询的闸门，按车道限并发：page（浏览器 /api）、sync（Covey /openapi）各有上限，两边加起来小于连接池，谁都占不满；
 *   排队有上限和最长等待，超了回 503（不无限堆在内存里）。车道从 AsyncLocalStorage 取，中间件按路径设（workbench.module.ts）。
 *   T1082：每条车道里排队分三档（PRIO：0 交互、1 普通、2 低），空出来的连接先给档高的；等得久的往前挪（每等 AGE_MS 毫秒升一档），
 *   低档不会饿死。哪一档由中间件按请求定（requestPrio）：发件和问回执、点了按钮（X-Covey-Intent: user）是 0，预取、统计、搜索是 2；
 *   Covey 那边取件、回执、小批推送是 0，大批推送是 2。总并发照旧是 page 4 + sync 2 = 6。
 * - 请求的耗时拆分（T1082）：同一个请求的查询在闸门里排队、在库里跑的时间（多条并行的按墙钟合并，不重复算），控制器写进
 *   Server-Timing 的 gate、db 两项（workbench.respond.ts）。
 * - Batcher：同一时刻好几个挂着等回执的请求，各自每 250 毫秒查一次库，合成一条 `op_id in (...)` 查询。
 */
import { AsyncLocalStorage } from 'async_hooks';
import { heapLimitMb, memLimitMb, rssMb } from './workbench.limits';

export type Pressure = 'ok' | 'high' | 'critical';
export const HIGH = 0.7;
export const CRITICAL = 0.85;
const SAMPLE_MS = 1000;

export interface MemReader {
  rss: () => number;
  limit: () => number;
  now: () => number;
}
const realReader: MemReader = {
  rss: rssMb,
  limit: (): number => memLimitMb() || heapLimitMb(),
  now: (): number => Date.now(),
};

export class MemoryGuard {
  private at = -Infinity;
  private level: Pressure = 'ok';
  /** 水位变过几次（日志用）；last 是上次变的时刻和读数 */
  changes = 0;
  last: { level: Pressure; rss: number; limit: number } = { level: 'ok', rss: 0, limit: 0 };

  private readonly read: MemReader;
  private readonly onChange: (l: Pressure, rss: number, limit: number) => void;

  constructor(read: MemReader = realReader, onChange: (l: Pressure, rss: number, limit: number) => void = () => undefined) {
    this.read = read;
    this.onChange = onChange;
  }

  pressure(): Pressure {
    const now: number = this.read.now();
    if (now - this.at < SAMPLE_MS) return this.level;
    this.at = now;
    const rss: number = this.read.rss();
    const limit: number = this.read.limit();
    const ratio: number = limit > 0 ? rss / limit : 0;
    const level: Pressure = ratio >= CRITICAL ? 'critical' : ratio >= HIGH ? 'high' : 'ok';
    if (level !== this.level) {
      this.level = level;
      this.changes += 1;
      this.last = { level, rss, limit };
      this.onChange(level, rss, limit);
    }
    return level;
  }
}

/** 进程里共用的一份；水位变了记一行（日志里看得见实例快到上限了） */
export const memory = new MemoryGuard(realReader, (level: Pressure, rss: number, limit: number): void => {
  // eslint-disable-next-line no-console
  console.warn(`[workbench] memory ${level}: rss ${rss} MB of ${limit} MB`);
});

export type Lane = 'page' | 'sync';
/** 排队的档：0 交互（先给）、1 普通、2 低（库忙时让路） */
export type Prio = 0 | 1 | 2;
export const PRIO_INTERACTIVE: Prio = 0;
export const PRIO_NORMAL: Prio = 1;
export const PRIO_LOW: Prio = 2;

/** 一个请求在闸门和库里花的时间（毫秒，墙钟：并行的几条查询重叠的部分只算一次） */
export interface ReqCost {
  lane: Lane;
  prio: Prio;
  gateMs: number;
  dbMs: number;
  queries: number;
  /** 下面四个是内部计数：此刻有几条在排队、在跑，从什么时刻起 */
  waiting: number;
  waitSince: number;
  running: number;
  runSince: number;
}
const reqStore = new AsyncLocalStorage<ReqCost>();
const clock = (): number => performance.now();

export function newCost(lane: Lane, prio: Prio = PRIO_NORMAL): ReqCost {
  return { lane, prio, gateMs: 0, dbMs: 0, queries: 0, waiting: 0, waitSince: 0, running: 0, runSince: 0 };
}

/** 在 lane 车道里跑 fn（中间件用；fn 里发起的查询都算这个车道、这一档） */
export function inLane<T>(lane: Lane, fn: () => T, prio: Prio = PRIO_NORMAL): T {
  return reqStore.run(newCost(lane, prio), fn);
}

/** 带着一份耗时记录跑 fn：fn 里的查询把排队、跑库的时间记进 cost */
export function inRequest<T>(cost: ReqCost, fn: () => T): T {
  return reqStore.run(cost, fn);
}

export function currentLane(): Lane {
  return reqStore.getStore()?.lane ?? 'page';
}

export function currentPrio(): Prio {
  return reqStore.getStore()?.prio ?? PRIO_NORMAL;
}

export function currentCost(): ReqCost | undefined {
  return reqStore.getStore();
}

function costEnter(c: ReqCost, what: 'wait' | 'run'): void {
  if (what === 'wait') {
    if (c.waiting++ === 0) c.waitSince = clock();
  } else if (c.running++ === 0) c.runSince = clock();
}

function costLeave(c: ReqCost, what: 'wait' | 'run'): void {
  if (what === 'wait') {
    if (--c.waiting === 0) c.gateMs += clock() - c.waitSince;
  } else if (--c.running === 0) c.dbMs += clock() - c.runSince;
}

/** 请求路径属于哪个车道：/openapi/ 是 Covey，其余是页面 */
export function laneOfPath(path: string): Lane {
  return /(^|\/)openapi\//u.test(path) ? 'sync' : 'page';
}

/** Covey 推来的一批多大算“大批”（字节，看 Content-Length）：小批是话题刚变、回执前后推的几条，先排；大批是后台整批推，让路 */
export const BULK_UPSERT_BYTES = 128 * 1024;

/**
 * 一个请求排第几档（K4）。page：发件和问回执总是 0；有 X-Covey-Intent 时 user 0、poll 1、prefetch 2；没有时统计 2，其余 1
 * （搜索 v68 起和别的页面请求一样是 1：⌘K 里边打边搜的页面带 user，是 0）。
 * sync：取件、回执 0；推送不超过 BULK_UPSERT_BYTES 是 0，超了（或不知道多大）是 2；传图、取附件 1，搬历史图片 2；
 * Covey 也可以带 X-Covey-Intent（同 page 的三种）。
 */
export function requestPrio(lane: Lane, method: string, path: string, intent: unknown, contentLength: unknown): Prio {
  const p: string = path.toLowerCase();
  const m: string = method.toUpperCase();
  const it: string = typeof intent === 'string' ? intent.trim().toLowerCase() : '';
  const byIntent: Prio | null = it === 'user' ? PRIO_INTERACTIVE : it === 'prefetch' ? PRIO_LOW : it === 'poll' ? PRIO_NORMAL : null;
  if (lane === 'page') {
    if ((m === 'POST' && /\/api\/outbox$/u.test(p)) || (m === 'GET' && /\/api\/outbox\/[^/]+$/u.test(p))) return PRIO_INTERACTIVE;
    if (byIntent !== null) return byIntent;
    return /\/api\/(stats|settings|memory|tidy|upgrade|quota|usage|schedules)$/u.test(p) ? PRIO_LOW : PRIO_NORMAL;
  }
  if (/\/openapi\/sync\/(inbox|ack)$/u.test(p)) return PRIO_INTERACTIVE;
  if (byIntent !== null) return byIntent;
  if (/\/openapi\/sync\/upsert$/u.test(p)) {
    const n: number = Number(contentLength);
    return Number.isFinite(n) && n > 0 && n <= BULK_UPSERT_BYTES ? PRIO_INTERACTIVE : PRIO_LOW;
  }
  if (/\/openapi\/sync\/blobs\//u.test(p)) return PRIO_LOW;
  return PRIO_NORMAL;
}

/** 闸门拒收（排队满了、等太久）：控制器把它变成 503 */
export class GateBusy extends Error {
  readonly lane: Lane;
  readonly why: 'queue' | 'wait';

  constructor(lane: Lane, why: 'queue' | 'wait') {
    super(why === 'queue' ? '服务端忙，稍后再试' : '服务端忙（库查询排队太久），稍后再试');
    this.lane = lane;
    this.why = why;
  }
}

export interface GateOptions {
  caps: Record<Lane, number>;
  /** 每条车道最多排多少个（三档加起来） */
  queueMax: number;
  /** 排队最久多少毫秒 */
  waitMs: number;
  /** 排队每等这么多毫秒往前挪一档（低档不饿死）；不设是 AGE_MS */
  ageMs?: number;
}
/** page 4 条 + sync 2 条 = 6 条，比平台包的 7 条池少 1 条，留给平台自己的查询 */
export const GATE_DEFAULTS: GateOptions = { caps: { page: 4, sync: 2 }, queueMax: 400, waitMs: 15000 };
/** 排队每等 1.5 秒升一档：低档最多等约 3 秒就和刚来的交互请求平起平坐 */
export const AGE_MS = 1500;

interface Waiter {
  go: () => void;
  timer: NodeJS.Timeout | null;
  prio: Prio;
  at: number;
}

export class Gate {
  readonly inflight: Record<Lane, number> = { page: 0, sync: 0 };
  /** 观测：各车道同时在跑的最多几条、排过队的次数、拒过几次；byPrio 是各档排过队的次数 */
  readonly peak: Record<Lane, number> = { page: 0, sync: 0 };
  readonly queued: Record<Lane, number> = { page: 0, sync: 0 };
  readonly refused: Record<Lane, number> = { page: 0, sync: 0 };
  readonly byPrio: Record<Lane, [number, number, number]> = { page: [0, 0, 0], sync: [0, 0, 0] };
  private readonly queues: Record<Lane, [Waiter[], Waiter[], Waiter[]]> = { page: [[], [], []], sync: [[], [], []] };

  readonly opts: GateOptions;
  private readonly now: () => number;

  constructor(opts: GateOptions = GATE_DEFAULTS, now: () => number = clock) {
    this.opts = opts;
    this.now = now;
  }

  get total(): number {
    return this.inflight.page + this.inflight.sync;
  }

  /** 这条车道此刻排着几个 */
  waiting(lane: Lane): number {
    const q = this.queues[lane];
    return q[0].length + q[1].length + q[2].length;
  }

  /** 在 lane 车道里跑 fn；满了按 prio 排队。onGo：轮到它、真正开始跑之前调（耗时记录用）。
   *  排队的轮到时，空出来的那条连接由 next() 直接记到它名下（inflight 先加上），醒来之前别的请求抢不走，并发不会多出 1 */
  async run<T>(lane: Lane, fn: () => PromiseLike<T> | T, prio: Prio = PRIO_NORMAL, onGo?: () => void): Promise<T> {
    if (this.inflight[lane] >= this.opts.caps[lane] || this.waiting(lane) > 0) await this.wait(lane, prio);
    else this.inflight[lane] += 1;
    if (this.inflight[lane] > this.peak[lane]) this.peak[lane] = this.inflight[lane];
    try {
      onGo?.();
      return await fn();
    } finally {
      this.inflight[lane] -= 1;
      this.next(lane);
    }
  }

  private wait(lane: Lane, prio: Prio): Promise<void> {
    if (this.waiting(lane) >= this.opts.queueMax) {
      this.refused[lane] += 1;
      return Promise.reject(new GateBusy(lane, 'queue'));
    }
    this.queued[lane] += 1;
    const p: Prio = prio === 0 || prio === 2 ? prio : PRIO_NORMAL;
    this.byPrio[lane][p] += 1;
    const q: Waiter[] = this.queues[lane][p];
    return new Promise<void>((resolve, reject) => {
      const w: Waiter = { go: resolve, timer: null, prio: p, at: this.now() };
      w.timer = setTimeout(() => {
        const i: number = q.indexOf(w);
        if (i >= 0) q.splice(i, 1);
        this.refused[lane] += 1;
        reject(new GateBusy(lane, 'wait'));
      }, this.opts.waitMs);
      q.push(w);
      // 万一此刻有空位（不该有：空位都由 next 直接交给排队的），马上按档分出去，不让排队的干等
      if (this.inflight[lane] < this.opts.caps[lane]) this.next(lane);
    });
  }

  /** 下一个轮到谁：三档各自的队头里，档 × AGE_MS − 已等的毫秒 最小的那个（同分先给档高的）；档内先来先给 */
  private pick(lane: Lane): Waiter[] | null {
    const age: number = this.opts.ageMs ?? AGE_MS;
    const now: number = this.now();
    let best: Waiter[] | null = null;
    let bestScore = Infinity;
    for (const q of this.queues[lane]) {
      const head: Waiter | undefined = q[0];
      if (!head) continue;
      const score: number = head.prio * age - (now - head.at);
      if (score < bestScore) {
        best = q;
        bestScore = score;
      }
    }
    return best;
  }

  private next(lane: Lane): void {
    if (this.inflight[lane] >= this.opts.caps[lane]) return;
    const w: Waiter | undefined = this.pick(lane)?.shift();
    if (!w) return;
    if (w.timer) clearTimeout(w.timer);
    this.inflight[lane] += 1;
    w.go();
  }
}

/** 进程里共用的闸门 */
export const gate = new Gate();

/** 服务只用 db.execute（妙搭的 drizzle 和自托管的包装都是）：WB_DB 提供的、各 service 注入的都是这个形状 */
export interface Executes {
  execute(query: unknown): Promise<unknown>;
}

/** 包一层：每条查询先过闸门，车道和档看当前请求；排队、跑库的时间记进当前请求的耗时（currentCost） */
export function gated<D extends Executes>(
  db: D,
  g: Gate = gate,
  lane: () => Lane = currentLane,
  busy: (e: GateBusy) => Error = (e) => e,
  prio: () => Prio = currentPrio,
): D {
  return new Proxy(db, {
    get(target: D, prop: string | symbol, receiver: unknown): unknown {
      if (prop === 'execute') {
        return (query: unknown): Promise<unknown> => {
          const cost: ReqCost | undefined = currentCost();
          let phase: 'wait' | 'run' | 'done' = 'wait';
          if (cost) {
            cost.queries += 1;
            costEnter(cost, 'wait');
          }
          const go = (): void => {
            if (!cost) return;
            costLeave(cost, 'wait');
            costEnter(cost, 'run');
            phase = 'run';
          };
          return g.run(lane(), () => target.execute(query), prio(), go)
            .finally(() => {
              if (cost && phase !== 'done') costLeave(cost, phase);
              phase = 'done';
            })
            .catch((e: unknown) => {
              throw e instanceof GateBusy ? busy(e) : e;
            });
        };
      }
      return Reflect.get(target, prop, receiver);
    },
  });
}

/**
 * 把同一时刻的很多次 get(key) 合成一次 fetch(keys)：第一个 get 之后等 delayMs 毫秒收齐，一次查完，各自拿自己的。
 * fetch 失败时这一批都失败（调用方照旧处理）。
 */
export class Batcher<K, V> {
  private pending: Map<K, { resolve: (v: V | undefined) => void; reject: (e: unknown) => void }[]> = new Map();
  private timer: NodeJS.Timeout | null = null;
  /** 观测：发过几次 fetch、合并了几次 get */
  fetches = 0;
  gets = 0;

  private readonly fetch: (keys: K[]) => Promise<Map<K, V>>;
  private readonly delayMs: number;

  constructor(fetch: (keys: K[]) => Promise<Map<K, V>>, delayMs = 15) {
    this.fetch = fetch;
    this.delayMs = delayMs;
  }

  get(key: K): Promise<V | undefined> {
    this.gets += 1;
    return new Promise<V | undefined>((resolve, reject) => {
      const list = this.pending.get(key) ?? [];
      list.push({ resolve, reject });
      this.pending.set(key, list);
      if (!this.timer) this.timer = setTimeout(() => void this.flush(), this.delayMs);
    });
  }

  private async flush(): Promise<void> {
    const batch = this.pending;
    this.pending = new Map();
    this.timer = null;
    this.fetches += 1;
    try {
      const got: Map<K, V> = await this.fetch([...batch.keys()]);
      for (const [k, list] of batch) for (const w of list) w.resolve(got.get(k));
    } catch (e) {
      for (const list of batch.values()) for (const w of list) w.reject(e);
    }
  }
}
