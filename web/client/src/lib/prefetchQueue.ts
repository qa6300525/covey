/* 预取的排队（T1081，打掉冷启 10–20 秒预热轰炸）：同时最多 limit 个在路上，其余排队；用户一点、一导航就把排着的和在路上的都取消
 * （AbortController，axios 认 signal），只留他要去的那一个。同一个 key 排着或在路上时不重复加。纯逻辑，单测在 scripts/prefetch.test.mjs。 */

interface PrefetchJob {
  key: string;
  /** 开始取；signal 在被取消时 abort（调用方接到 react-query 的 cancelQueries 上，状态回到取之前） */
  run: (signal: AbortSignal) => Promise<unknown>;
}

interface PrefetchQueue {
  add: (job: PrefetchJob) => void;
  /** 取消排着的和在路上的（except 那一个留着：用户正要去的） */
  abort: (except?: string) => void;
  size: () => { waiting: number; running: number };
  has: (key: string) => boolean;
}

export function createPrefetchQueue(limit = 2): PrefetchQueue {
  const waiting: PrefetchJob[] = [];
  const running = new Map<string, AbortController>();
  const pump = (): void => {
    while (running.size < limit && waiting.length) {
      const job: PrefetchJob = waiting.shift() as PrefetchJob;
      const ac = new AbortController();
      running.set(job.key, ac);
      let p: Promise<unknown>;
      try {
        p = job.run(ac.signal);
      } catch (e) {
        p = Promise.reject(e);
      }
      void p.catch(() => undefined).finally(() => {
        if (running.get(job.key) === ac) running.delete(job.key);
        pump();
      });
    }
  };
  return {
    add: (job: PrefetchJob): void => {
      if (running.has(job.key) || waiting.some((w: PrefetchJob) => w.key === job.key)) return;
      waiting.push(job);
      pump();
    },
    abort: (except?: string): void => {
      for (let i = waiting.length - 1; i >= 0; i -= 1) if (waiting[i].key !== except) waiting.splice(i, 1);
      for (const [k, ac] of [...running]) {
        if (k === except) continue;
        ac.abort();
        running.delete(k);
      }
    },
    size: () => ({ waiting: waiting.length, running: running.size }),
    has: (key: string): boolean => running.has(key) || waiting.some((w: PrefetchJob) => w.key === key),
  };
}
