// 全站共用一个计时器（T86 体检 #21b）：以前 27 处 useTick 各开一个 setInterval，页面切到后台也一直走。
// 现在只有一个 1 秒一拍的计时器，各处按自己的间隔到点才收到；页面隐藏时停掉，回来时先让各处补一次再接着走。
// 纯逻辑在 makeTicker 里（单测在 scripts/tick.test.mjs 用假时钟测），useTick / useNow 用的是 ticker 这一个实例。

/** 一拍多久：用到的最短间隔是 1 秒 */
export const TICK_BASE_MS = 1000;

export interface TickerEnv {
  now: () => number;
  setInterval: (fn: () => void, ms: number) => number;
  clearInterval: (id: number) => void;
  hidden: () => boolean;
}

export interface Ticker {
  /** 每 ms 毫秒叫一次 fn(现在的毫秒数)；返回退订 */
  subscribe: (ms: number, fn: (now: number) => void) => () => void;
  /** 页面显隐变了时调：隐藏就停表；回来让各处补一次再接着走 */
  visibility: () => void;
  /** 现在开着的计时器个数（0 或 1），单测用 */
  running: () => number;
}

interface Sub {
  ms: number;
  last: number;
  fn: (now: number) => void;
}

export function makeTicker(env: TickerEnv): Ticker {
  const subs = new Set<Sub>();
  let timer: number | null = null;
  const beat = (): void => {
    const now: number = env.now();
    // 早到几十毫秒也算到点：拍子和各处的间隔对不齐，不让 2 秒的拖成 3 秒
    for (const s of subs) {
      if (now - s.last >= s.ms - 50) {
        s.last = now;
        s.fn(now);
      }
    }
  };
  const stop = (): void => {
    if (timer !== null) {
      env.clearInterval(timer);
      timer = null;
    }
  };
  const start = (): void => {
    if (timer === null && subs.size > 0 && !env.hidden()) timer = env.setInterval(beat, TICK_BASE_MS);
  };
  return {
    subscribe(ms: number, fn: (now: number) => void): () => void {
      const s: Sub = { ms: Math.max(1, ms), last: env.now(), fn };
      subs.add(s);
      start();
      return () => {
        subs.delete(s);
        if (subs.size === 0) stop();
      };
    },
    visibility(): void {
      if (env.hidden()) {
        stop();
        return;
      }
      const now: number = env.now();
      for (const s of subs) {
        s.last = now;
        s.fn(now);
      }
      start();
    },
    running: () => (timer === null ? 0 : 1),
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
