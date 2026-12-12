import { useEffect, useRef, useState } from 'react';
import { useQueryClient, type Query, type QueryClient } from '@tanstack/react-query';
import type { SnapshotResponse } from '@shared/api.interface';
import type { TurnsWire } from '@client/src/api/workbench';
import { bootTurns, bootWho, buildIdbEntry, dropBoot, clearStored, onLateBoot, pruneIdb, saveIdb, SAVE_EVERY_MS, settle, siteOf, storeNow, whoOf, type IdbEntry } from '@client/src/data/snapCache';
import { pendingOps } from '@client/src/data/pendingOps';
import { recheckAwaitingOps, resumePendingOps } from '@client/src/cv/sendOp';
import { clearImChatCache } from '@client/src/cv/imChat';
import { clearNoteDraftScope, scanAndCleanLegacyNoteDrafts, setNoteDraftScope } from '@client/src/cv/noteStore';
import { setSyncedAt, getSyncedAt } from '@client/src/lib/syncMeta';
import { syncTopicIndex } from '@client/src/lib/topicIndex';
import { markCompactSnap } from '@client/src/lib/compactSnap';
import { whenIdle } from '@client/src/lib/idle';
import { seedBootSync, snapshotFetched, snapshotSyncMeta } from './use-snapshot';
import { SNAPSHOT_KEY, turnsKey, useMe } from './use-workbench';

/** 冷启动读到的最近几个话题放进查询缓存（Shell 第一次画的时候做一次，话题页挂上时已经有了；更新时刻是存下的那一刻，照常马上取增量） */
function seedTurns(qc: QueryClient): void {
  for (const [key, t] of Object.entries(bootTurns())) {
    if (qc.getQueryData(turnsKey(key))) continue;
    qc.setQueryData<TurnsWire>(turnsKey(key), t.data, { updatedAt: t.at });
  }
}

/**
 * 首屏本地快照的写和管（T992，data/snapCache.ts 讲规矩）：挂在 Shell 上一份。
 * - /api/me 回来：身份和冷启动时读的不一样就撤掉画出来的快照（重取）；一样才开始写。身份没验过之前不写。
 * - 写（T1081，IndexedDB）：切到后台、关页面时写一次；在前台时最多每分钟一次，快照、大厅、最近的话题真变了才写；都在空闲时做。
 *   以前快照、大厅一有新数据就去抖 350 毫秒写一次 localStorage（大厅每 2 秒、有任务在跑时几秒一次，每次几次 JSON.stringify 一两百 KB）。
 * - /api/me 回 401、403（退出登录、会话失效）：整份清掉。
 */
export function useSnapshotCache(): void {
  const qc: QueryClient = useQueryClient();
  useState(() => seedTurns(qc));
  const me = useMe();
  const who: string | null = me.data ? whoOf(me.data) : null;
  const whoRef = useRef<string | null>(null);
  const kickSaveRef = useRef<(() => void) | null>(null);
  const status: number | undefined = (me.error as { response?: { status?: number } } | null)?.response?.status;

  // 本地快照来晚了（IndexedDB 超过 150 毫秒才读到）：还空着的快照、大厅、话题补上（已经从线上取到的不动）
  useEffect(() => onLateBoot((e: IdbEntry) => {
    if (!qc.getQueryData(SNAPSHOT_KEY)) {
      if (e.snapshot.compact === true) markCompactSnap();
      seedBootSync(e);
      qc.setQueryData(SNAPSHOT_KEY, e.snapshot, { updatedAt: e.at });
      setSyncedAt(e.snapshot.synced_at);
      syncTopicIndex(e.snapshot.topics);
    }
    // 旧单一大厅缓存不再回灌到新纯管家查询键，避免旧版本地缓存里混杂的负责人轮次首屏闪现
    for (const [key, t] of Object.entries(e.turns)) {
      if (!qc.getQueryData(turnsKey(key))) qc.setQueryData<TurnsWire>(turnsKey(key), t.data, { updatedAt: t.at });
    }
  }), [qc]);

  useEffect(() => {
    if (!who) return;
    if (settle(storeNow(), who, bootWho())) {
      // 画出来的是别的身份留下的：整份清掉、整页重来（查询的初始数据是建它时拿的，reset 会把它还原回来）
      dropBoot();
      clearStored();
      void clearNoteDraftScope();
      void clearImChatCache({ all: true });
      void pendingOps.clearStored();
      window.location.reload();
      return;
    }
    whoRef.current = who;
    kickSaveRef.current?.();
    setNoteDraftScope(siteOf(window.location), who);
    void pendingOps.setScope(siteOf(window.location), who).then(() => resumePendingOps(qc));
    whenIdle(() => void pruneIdb(siteOf(window.location), who), 5000);
    whenIdle(() => void scanAndCleanLegacyNoteDrafts(siteOf(window.location), who), 3000);
  }, [who, qc]);

  useEffect(() => {
    if (status !== 401 && status !== 403) return;
    whoRef.current = null;
    dropBoot();
    clearStored();
    void clearNoteDraftScope();
    void clearImChatCache({ all: true });
    void pendingOps.clearStored();
  }, [status]);

  useEffect(() => {
    const cache = qc.getQueryCache();
    let timer: number | undefined;
    let cancelIdle: (() => void) | null = null;
    let sig: unknown[] = [];
    /** 这几样都还是上次写下时的那个对象：没变，不写 */
    const same = (next: unknown[]): boolean => next.length === sig.length && next.every((x: unknown, i: number) => x === sig[i]);
    const flush = (): void => {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = undefined;
      cancelIdle?.();
      cancelIdle = null;
      const w: string | null = whoRef.current;
      const sq: Query | undefined = cache.find({ queryKey: SNAPSHOT_KEY });
      // 首份线上快照未到前绝不落盘：防止 onLateBoot 或未读本地乐观改写触发 flush 把 IndexedDB 里原有 sync 游标抹成 null
      if (!w || !sq || sq.state.dataUpdateCount === 0 || !snapshotFetched()) return;
      const snap = sq.state.data as SnapshotResponse | undefined;
      if (!snap) return;
      // 最近从线上取过的话题（预取的也算）
      const topics = cache.findAll({ queryKey: ['turns'] })
        .filter((q: Query) => q.state.dataUpdateCount > 0 && q.state.data && typeof q.queryKey[1] === 'string')
        .map((q: Query) => ({ key: q.queryKey[1] as string, at: q.state.dataUpdatedAt, data: q.state.data as TurnsWire }));
      const sync = snapshotSyncMeta(snap);
      const next: unknown[] = [snap.topics, snap.projects, snap.questions, sync?.cursor ?? null, sync?.dataRev ?? null, ...topics.map((t) => t.data.turns)];
      if (same(next)) return;
      sig = next;
      // 同步时刻不在快照缓存里（lib/syncMeta.ts），存的时候放回去，冷启时“最后同步”照旧；不重复写入无人读取的旧 IdbEntry.room；
      // localStorage 轻游标由 saveIdb 在 IndexedDB 事务完成后再同步写入，保证轻游标绝不跑在 IndexedDB 底稿前面
      const site: string = siteOf(window.location);
      const e = buildIdbEntry(site, w, { ...snap, synced_at: getSyncedAt() }, null, sq.state.dataUpdatedAt, 0, topics, sync);
      void saveIdb(e);
    };
    const idleFlush = (): void => {
      if (!cancelIdle) cancelIdle = whenIdle(flush, 800);
    };
    // 首次落盘在 300 毫秒 + 空闲 800 毫秒内尽早持久化（含增量游标，短停留刷新也能命中增量冷启）；之后前台最多每分钟写一次
    const sched = (): void => {
      if (timer !== undefined) return;
      if (sig.length === 0) {
        timer = window.setTimeout(() => {
          timer = undefined;
          idleFlush();
        }, 300);
        return;
      }
      timer = window.setTimeout(() => {
        timer = undefined;
        idleFlush();
      }, SAVE_EVERY_MS);
    };
    kickSaveRef.current = () => {
      if (sig.length === 0 && snapshotFetched() && cache.find({ queryKey: SNAPSHOT_KEY })?.state.dataUpdateCount) sched();
    };
    if (whoRef.current) kickSaveRef.current();
    const off = cache.subscribe((ev) => {
      const k: unknown = ev.query.queryKey[0];
      if ((k === SNAPSHOT_KEY[0] || k === 'turns') && ev.type === 'updated' && ev.action.type === 'success') sched();
    });
    const onHide = (): void => {
      if (document.visibilityState === 'hidden') {
        flush();
        void pendingOps.flush();
      } else {
        recheckAwaitingOps(qc);
      }
    };
    const onPageHide = (): void => {
      flush();
    };
    const onOnline = (): void => {
      recheckAwaitingOps(qc);
    };
    document.addEventListener('visibilitychange', onHide);
    window.addEventListener('online', onOnline);
    window.addEventListener('pagehide', onPageHide);
    return () => {
      kickSaveRef.current = null;
      off();
      document.removeEventListener('visibilitychange', onHide);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('pagehide', onPageHide);
      if (timer !== undefined) window.clearTimeout(timer);
      cancelIdle?.();
    };
  }, [qc]);
}
