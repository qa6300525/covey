// 全站共用分桶计时器（T86 体检 #21b + W50 UI-B5 分桶时钟）：
// 1. 按间隔 ms 分桶归组，每拍只遍历少量桶（通常 1~4 个），不再扫描数百个单独订阅；
// 2. ms <= 0 或非有限数直接忽略（已完成轮次零订阅、零定时开销）；
// 3. 全局最多只开 1 个主计时器，其步长自适应当前最密桶的间隔（仅有 30s/60s 慢桶时不按 1s 空醒）；
// 4. 页面切到后台时停表，回来时先让各桶补一次再按最密步长恢复。

/** 一拍的最短基准间隔（ms） */
export const TICK_BASE_MS = 1000;

export interface TickerEnv {
  now: () => number;
  setInterval: (fn: () => void, ms: number) => number;
  clearInterval: (id: number) => void;
  hidden: () => boolean;
}

export interface Ticker {
  /** 每 ms 毫秒叫一次 fn(现在的毫秒数)；ms <= 0 或非有限数不订阅；返回退订 */
  subscribe: (ms: number, fn: (now: number) => void) => () => void;
  /** 页面显隐变了时调：隐藏就停表；回来让各处补一次再接着走 */
  visibility: () => void;
  /** 现在开着的计时器个数（0 或 1），单测用 */
  running: () => number;
  /** 当前活跃的分桶数（去重后的间隔种类数），单测与诊断用 */
  buckets: () => number;
  /** 当前各分桶的间隔（ms 升序），单测用 */
  bucketIntervals: () => number[];
}

interface Bucket {
  ms: number;
  last: number;
  listeners: Set<(now: number) => void>;
}

const NOOP = (): void => {};

function gcd(a: number, b: number): number {
  let x = Math.abs(Math.round(a));
  let y = Math.abs(Math.round(b));
  while (y !== 0) {
    const t = x % y;
    x = y;
    y = t;
  }
  return x || TICK_BASE_MS;
}

export function makeTicker(env: TickerEnv): Ticker {
  const bucketMap = new Map<number, Bucket>();
  let timer: number | null = null;
  let timerStep = 0;

  const desiredStep = (): number => {
    if (bucketMap.size === 0) return 0;
    let step = 0;
    for (const ms of bucketMap.keys()) {
      step = step === 0 ? ms : gcd(step, ms);
    }
    return Math.max(TICK_BASE_MS, step);
  };

  const beat = (): void => {
    const now: number = env.now();
    // 按桶判定：每个桶每拍只比较一次，早到 50ms 以内也算到点，不让 2 秒拖成 3 秒
    for (const b of [...bucketMap.values()]) {
      if (now - b.last >= b.ms - 50) {
        b.last = now;
        for (const fn of [...b.listeners]) fn(now);
      }
    }
  };

  const stop = (): void => {
    if (timer !== null) {
      env.clearInterval(timer);
      timer = null;
      timerStep = 0;
    }
  };

  const syncTimer = (): void => {
    if (bucketMap.size === 0 || env.hidden()) {
      stop();
      return;
    }
    const want: number = desiredStep();
    if (timer !== null && timerStep === want) return;
    stop();
    timerStep = want;
    timer = env.setInterval(beat, want);
  };

  return {
    subscribe(ms: number, fn: (now: number) => void): () => void {
      if (!Number.isFinite(ms) || ms <= 0) return NOOP;
      const key: number = Math.max(1, Math.round(ms));
      let bucket: Bucket | undefined = bucketMap.get(key);
      if (!bucket) {
        bucket = { ms: key, last: env.now(), listeners: new Set() };
        bucketMap.set(key, bucket);
      }
      bucket.listeners.add(fn);
      syncTimer();
      let active = true;
      return () => {
        if (!active) return;
        active = false;
        const cur: Bucket | undefined = bucketMap.get(key);
        if (!cur) return;
        cur.listeners.delete(fn);
        if (cur.listeners.size === 0) bucketMap.delete(key);
        syncTimer();
      };
    },
    visibility(): void {
      if (env.hidden()) {
        stop();
        return;
      }
      const now: number = env.now();
      for (const b of [...bucketMap.values()]) {
        b.last = now;
        for (const fn of [...b.listeners]) fn(now);
      }
      syncTimer();
    },
    running: () => (timer === null ? 0 : 1),
    buckets: () => bucketMap.size,
    bucketIntervals: () => [...bucketMap.keys()].sort((a, b) => a - b),
  };
}

const hasDom: boolean = typeof window !== 'undefined' && typeof document !== 'undefined';

/** 页面用的那一个 */
export const ticker: Ticker = makeTicker({
  now: () => Date.now(),
  setInterval: (fn: () => void, ms: number): number => (hasDom ? window.setInterval(fn, ms) : 0),
  clearInterval: (id: number): void => {
    if (hasDom) window.clearInterval(id);
  },
  hidden: () => hasDom && document.visibilityState === 'hidden',
});

if (hasDom) document.addEventListener('visibilitychange', () => ticker.visibility());
