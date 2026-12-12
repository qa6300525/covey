import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef } from 'react';
import { TURNS_PREFETCH } from '@client/src/api/workbench';
import { askedKeys, needsWarm, warmList, warmMax, warmSig, WARM_CONCURRENCY, WARM_STALE_MS } from '@client/src/data/warmup';
import { createPrefetchQueue } from '@client/src/lib/prefetchQueue';
import { onIntent } from '@client/src/lib/navIntent';
import { whenIdle } from '@client/src/lib/idle';
import { useIsDesktop } from './use-breakpoint';
import { KEEP_MS, turnsKey, HOVER_INTENT_MS, touchOnly } from './query-shared';
import { keepCursor, fetchMerged } from './use-turns';
import { snapshotFetched, useSnapshot } from './use-snapshot';

/* 预取（T1081）：全局一个队列，同时最多 2 个在路上，每个只取最近 25 轮、带 prefetch 意图（服务端忙时让路）；
 * 用户一点导航，排着的和在路上的都取消（只留他要去的那个话题）。 */
const prefetchQueue = createPrefetchQueue(WARM_CONCURRENCY);

let prefetchQc: QueryClient | null = null;

/** 路径打开的是哪个话题（话题页、专项里点开的话题）；不是话题页是 undefined */
export function topicOfPath(path: string): string | undefined {
  const m: RegExpExecArray | null = /^\/(?:projects\/[^/]+\/t|topics)\/([^/?#]+)/u.exec(path);
  if (!m) return undefined;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

/** 路径打开的是哪个专项页（不含专项内单话题子路由）；用于预取队列保活当前目标专项 */
export function projectOfPath(path: string): string | undefined {
  if (/^\/projects\/[^/]+\/t\//u.test(path)) return undefined;
  const m: RegExpExecArray | null = /^\/projects\/([^/?#]+)/u.exec(path);
  if (!m) return undefined;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}

function prefetchKeyOfPath(path: string): string | undefined {
  const topic: string | undefined = topicOfPath(path);
  if (topic) return topic;
  const project: string | undefined = projectOfPath(path);
  return project ? `project:${project}` : undefined;
}

onIntent((to: string) => prefetchQueue.abort(prefetchKeyOfPath(to)));

/** 将其他低优先级预取任务（如专项详情）并入统一并发上限队列，导航意图到达时自动取消 */
export function enqueuePrefetch(item: { key: string; run: (signal: AbortSignal) => Promise<unknown> }): void {
  prefetchQueue.add(item);
}

/** 预取一个话题最近的几轮：缓存里 5 秒内取过、或正在取，就不取 */
export function prefetchTurns(qc: QueryClient, key: string): void {
  if (!key) return;
  prefetchQc = qc;
  const st = qc.getQueryState(turnsKey(key));
  if (st?.fetchStatus === 'fetching' || (st?.data && Date.now() - st.dataUpdatedAt < 5000)) return;
  prefetchQueue.add({
    key,
    run: (signal: AbortSignal) => {
      // 被取消时交给 react-query 撤回这次取数（状态回到取之前，不留一个“出错”的话题）
      signal.addEventListener('abort', () => {
        // 这个话题正有页面在看（用户点进去了、复用了这次取数）就不撤
        const q = prefetchQc?.getQueryCache().find({ queryKey: turnsKey(key), exact: true });
        if (q && q.getObserversCount() === 0) void prefetchQc?.cancelQueries({ queryKey: turnsKey(key), exact: true });
      }, { once: true });
      return qc.prefetchQuery({
        queryKey: turnsKey(key),
        queryFn: ({ signal: s }) => fetchMerged(qc, key, { limit: TURNS_PREFETCH, intent: 'prefetch', signal: s }),
        structuralSharing: keepCursor,
        staleTime: 5000,
        gcTime: KEEP_MS,
      });
    },
  });
}

let hoverTimer = 0;

export function hoverPrefetch(qc: QueryClient, key: string): { onMouseEnter?: () => void; onMouseLeave?: () => void } {
  if (!key || touchOnly()) return {};
  return {
    onMouseEnter: (): void => {
      window.clearTimeout(hoverTimer);
      hoverTimer = window.setTimeout(() => prefetchTurns(qc, key), HOVER_INTENT_MS);
    },
    onMouseLeave: (): void => window.clearTimeout(hoverTimer),
  };
}

/**
 * 首屏快照从线上取到、浏览器空闲以后，把要紧的话题先取好最近几轮（等你、在做、没看过、最近的几个：电脑 6 个、手机 3 个），
 * 点进去时已在缓存里。delayMs：非话题页（记忆中心、设置）再晚一点开始，让出首屏
 */
export function useWarmup(delayMs = 0): void {
  const qc: QueryClient = useQueryClient();
  const { data } = useSnapshot();
  const phone: boolean = !useIsDesktop();
  // 依赖是集合不是顺序（data/warmup.ts）：在做的话题一推进顺序就变，以前每变一次就把 24 个话题的轮次重取一遍
  const list: string[] = useMemo(() => warmList(data?.topics ?? [], warmMax(phone), askedKeys(data?.questions)), [data, phone]);
  const sig: string = warmSig(list);
  const latest = useRef<string[]>(list);
  latest.current = list;
  const ready: boolean = snapshotFetched() && !!data;
  useEffect(() => {
    if (!ready) return undefined;
    let cancelIdle: (() => void) | null = null;
    const t: number = window.setTimeout(() => {
      cancelIdle = whenIdle(() => {
        const now: number = Date.now();
        for (const k of latest.current) if (needsWarm(qc.getQueryState(turnsKey(k))?.dataUpdatedAt, now)) prefetchTurns(qc, k);
      }, 3000);
    }, delayMs);
    return () => {
      window.clearTimeout(t);
      cancelIdle?.();
    };
  }, [sig, ready, qc, delayMs]);
}

/** 用户点了某处、开始导航：取消排着的预取（Shell 在路由变化时也调） */
export const abortPrefetch = (except?: string): void => prefetchQueue.abort(except);
export { WARM_STALE_MS };
