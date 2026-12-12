/* 未同步老话题与归档/外部直答话题取回页（数据约定 v68）：
 * - 通过搜索、⌘K 或聊天区带 ?fetch=1 进入时自动发 topic_fetch 取回；
 * - 通过直达链接或派出话题胶囊进入未同步老话题时先停在明确状态页，提供一键「取回话题」与「返回看板」；
 * - 对等回执与回执后等快照同步均施加总超时保护，超时给出准确说明并允许重试，不再无限转圈或错写“请求没发出去”。 */
import React, { useCallback, useEffect, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { AlertTriangle, Clock, Download, History, Loader2, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { newOpId, turnsKey, useWebOps } from '@client/src/hooks/use-workbench';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { usePaneId, usePaneLocation, usePaneNavigate } from './PaneContext';
import { TopicBadge } from './RoleAvatar';
import { sendOp, type OpResult } from './sendOp';
import { closePaneTab, setWorkTabTitle } from './splitLayout';
import { stripOneShotSearchParams } from './topicSlot';
import { canDo } from './webOps';
import { tabId } from './workTabs';
import {
  ARCHIVE_FETCH_RECEIPT_TIMEOUT_MS,
  ARCHIVE_FETCH_SYNC_TIMEOUT_MS,
  ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
  formatUnsyncedTabTitle,
  readTopicHint,
  remainingSyncTimeoutMs,
  remainingTotalTimeoutMs,
  rememberTopicHint,
  resolveArchiveFetchView,
  type ArchiveFetchOrigin,
  type ArchiveFetchSnapshot,
  type ArchiveFetchView,
  type TopicHint,
} from './archiveFetchState';
import './archive-fetch.css';

interface FetchSession {
  startedAt: number;
  doneAt: number | null;
  result: OpResult | null;
}

/** 这一页开着时已经发过的（StrictMode 下 effect 跑两遍也只发一次） */
const asked = new Set<string>();
/** 正在进行中的 topic_fetch 请求：供聊天页预发后挂载的 ArchiveFetch 共享同一结果 */
const inFlight = new Map<string, Promise<OpResult>>();
/** 按话题记录本次取回的起止时间与回执，支持重挂衔接与总超时计算 */
const sessions = new Map<string, FetchSession>();
/** 当前挂载在屏上的未同步老话题状态页引用计数（含分屏非聚焦格），供 Shell 快照裁剪豁免 */
const mountedUnsyncedCounts = new Map<string, number>();

/** 当前会话中正在向后端取回的归档或外部直答话题 key（供分屏与顶签保活裁剪豁免） */
export const getFetchingTopicKeys = (): ReadonlySet<string> => asked;

/** 当前在屏展示未同步老话题状态页的话题 key 集合（供 Shell 快照裁剪豁免，不误顶回看板） */
export const getPreservedUnsyncedTopicKeys = (): ReadonlySet<string> => new Set<string>(mountedUnsyncedCounts.keys());

export const fetchWanted = (search: string): boolean => new URLSearchParams(search).get('fetch') === '1';

export const fetchFromChat = (search: string): boolean => new URLSearchParams(search).get('from') === 'chat';

function clearTopicSession(topicKey: string): void {
  asked.delete(topicKey);
  sessions.delete(topicKey);
}

/** 话题进入快照后（含无 ?fetch=1 的直达/胶囊取回路径），同步清理会话去重与计时记录 */
export function clearTopicFetchSession(topicKey: string): void {
  const key: string = topicKey.trim();
  if (!key) return;
  clearTopicSession(key);
}

/** 发起一次 topic_fetch 取回网页可见数据（同会话去重，超时或失败放行重试） */
export function requestTopicFetch(topicKey: string, qc: QueryClient): Promise<OpResult> | null {
  const key: string = topicKey.trim();
  if (!key) return null;
  const existing: Promise<OpResult> | undefined = inFlight.get(key);
  if (existing) return existing;
  if (asked.has(key)) return null;
  const startedAt: number = Date.now();
  asked.add(key);
  sessions.set(key, { startedAt, doneAt: null, result: null });
  const p: Promise<OpResult> = sendOp(
    { op_id: newOpId(), kind: 'topic_fetch', topic_key: key, payload: {} },
    qc,
    undefined,
    undefined,
    ARCHIVE_FETCH_RECEIPT_TIMEOUT_MS,
  ).then((r: OpResult) => {
    inFlight.delete(key);
    const prev: FetchSession | undefined = sessions.get(key);
    const baseStart: number = prev?.startedAt ?? startedAt;
    sessions.set(key, {
      startedAt: baseStart,
      doneAt: r.phase === 'done' ? Date.now() : null,
      result: r,
    });
    if (r.phase !== 'done') asked.delete(key);
    return r;
  });
  inFlight.set(key, p);
  return p;
}

function initialSnapshotFor(topicKey: string, auto: boolean): ArchiveFetchSnapshot {
  const rec: FetchSession | undefined = sessions.get(topicKey);
  if (rec) {
    return {
      requested: true,
      startedAt: rec.startedAt,
      doneAt: rec.doneAt,
      result: rec.result,
    };
  }
  return {
    requested: auto || inFlight.has(topicKey),
    startedAt: auto ? Date.now() : null,
    doneAt: null,
    result: null,
  };
}

export const ArchiveFetch: React.FC<{
  topicKey: string;
  here: boolean;
  /** true：挂载后自动发 topic_fetch（搜索/⌘K/聊天直答）；false：直达未同步老话题，先展示状态页等用户点击取回 */
  auto?: boolean;
  hint?: TopicHint | null;
}> = ({ topicKey, here, auto = true, hint = null }) => {
  const qc = useQueryClient();
  const nav = usePaneNavigate();
  const loc = usePaneLocation();
  const paneId: string = usePaneId();
  const paneActive: boolean = usePaneActive();
  const ops = useWebOps();
  const opsReady: boolean = ops !== undefined;
  const able: boolean = canDo(ops, 'topic_fetch');
  const fromChat: boolean = fetchFromChat(loc.search);
  const origin: ArchiveFetchOrigin = fromChat ? 'chat' : auto ? 'search' : 'direct';
  const effectiveHint: TopicHint | null = hint ?? readTopicHint(topicKey);

  const [snapState, setSnapState] = useState<ArchiveFetchSnapshot>(() => initialSnapshotFor(topicKey, auto));
  const [tries, setTries] = useState<number>(0);
  const [now, setNow] = useState<number>(() => Date.now());
  const [prevKey, setPrevKey] = useState<string>(topicKey);
  const [prevAuto, setPrevAuto] = useState<boolean>(auto);

  if (prevKey !== topicKey || prevAuto !== auto) {
    setPrevKey(topicKey);
    setPrevAuto(auto);
    setSnapState(initialSnapshotFor(topicKey, auto));
    setNow(Date.now());
  }

  // 记住随路由传入的话题编号与标题，便于切页重挂或分屏态持续展示
  useEffect(() => {
    if (topicKey && hint) rememberTopicHint(topicKey, hint);
  }, [topicKey, hint]);

  // 为未同步/取回中的话题页签设置友好标题，不再在桌面标签栏裸露 32 位十六进制 key
  useEffect(() => {
    if (here || !topicKey) return;
    setWorkTabTitle({ type: 'topic', key: topicKey }, formatUnsyncedTabTitle(effectiveHint, origin));
  }, [here, topicKey, effectiveHint, origin]);

  // 仅在可见窗格展示状态页时登记引用计数：双栏非聚焦可见窗格照常豁免，藏进保活池的后端未知页签不再滞留
  useEffect(() => {
    if (here || !topicKey || !paneActive) return undefined;
    mountedUnsyncedCounts.set(topicKey, (mountedUnsyncedCounts.get(topicKey) ?? 0) + 1);
    return () => {
      const next: number = (mountedUnsyncedCounts.get(topicKey) ?? 1) - 1;
      if (next <= 0) mountedUnsyncedCounts.delete(topicKey);
      else mountedUnsyncedCounts.set(topicKey, next);
    };
  }, [here, topicKey, paneActive]);

  // 触发或接续取回请求
  useEffect(() => {
    if (!able || here || !snapState.requested) return undefined;
    let alive = true;
    const syncFromSession = (): void => {
      if (!alive) return;
      const rec: FetchSession | undefined = sessions.get(topicKey);
      if (rec) {
        setSnapState({
          requested: true,
          startedAt: rec.startedAt,
          doneAt: rec.doneAt,
          result: rec.result,
        });
      }
      setNow(Date.now());
    };

    const inflightReq: Promise<OpResult> | undefined = inFlight.get(topicKey);
    if (inflightReq) {
      syncFromSession();
      void inflightReq.then(() => syncFromSession());
      return () => {
        alive = false;
      };
    }

    const rec: FetchSession | undefined = sessions.get(topicKey);
    if (rec?.result) {
      syncFromSession();
      return undefined;
    }

    if (asked.has(topicKey)) return undefined;
    const req: Promise<OpResult> | null = requestTopicFetch(topicKey, qc);
    syncFromSession();
    if (req) {
      void req.then(() => syncFromSession());
    }
    return () => {
      alive = false;
    };
  }, [able, here, snapState.requested, topicKey, qc, tries]);

  // 话题已经进入快照：清理会话记录、刷新可能缓存的 404 轮次、并移除一次性 ?fetch=1 参数（保留 ?seq= 等深链）
  useEffect(() => {
    if (!here) return;
    clearTopicSession(topicKey);
    if (qc.getQueryState(turnsKey(topicKey))?.status === 'error') {
      void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
    }
    if (fetchWanted(loc.search) || fetchFromChat(loc.search)) {
      const cleaned: string | null = stripOneShotSearchParams(loc, ['fetch', 'from']);
      if (cleaned) nav(cleaned, { replace: true });
    }
  }, [here, loc, nav, qc, topicKey]);

  const view: ArchiveFetchView = resolveArchiveFetchView({
    opsReady,
    able,
    origin,
    state: snapState,
    now,
  });

  // 为请求中与回执后等同步阶段设置精确的总超时定时器，超时即释放去重锁并允许重试
  useEffect(() => {
    if (here) return undefined;
    if (view.stage !== 'syncing' && view.stage !== 'requesting') return undefined;
    const waitMs: number | null = view.stage === 'syncing'
      ? remainingSyncTimeoutMs(snapState.startedAt, snapState.doneAt, Date.now(), ARCHIVE_FETCH_SYNC_TIMEOUT_MS, ARCHIVE_FETCH_TOTAL_TIMEOUT_MS)
      : remainingTotalTimeoutMs(snapState.startedAt, Date.now(), ARCHIVE_FETCH_TOTAL_TIMEOUT_MS);
    if (waitMs === null) return undefined;

    const finishCheck = (): void => {
      const ts: number = Date.now();
      const left: number | null = view.stage === 'syncing'
        ? remainingSyncTimeoutMs(snapState.startedAt, snapState.doneAt, ts, ARCHIVE_FETCH_SYNC_TIMEOUT_MS, ARCHIVE_FETCH_TOTAL_TIMEOUT_MS)
        : remainingTotalTimeoutMs(snapState.startedAt, ts, ARCHIVE_FETCH_TOTAL_TIMEOUT_MS);
      if (left !== null && left <= 0) {
        asked.delete(topicKey);
      }
      setNow(ts);
    };

    const timer: number = window.setTimeout(finishCheck, Math.max(50, waitMs + 20));
    const onVisible = (): void => {
      if (document.visibilityState === 'visible') finishCheck();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [here, view.stage, snapState.startedAt, snapState.doneAt, topicKey]);

  const startFetch = useCallback((): void => {
    clearTopicSession(topicKey);
    const ts: number = Date.now();
    setNow(ts);
    setSnapState({
      requested: true,
      startedAt: ts,
      doneAt: null,
      result: null,
    });
    setTries((n: number) => n + 1);
  }, [topicKey]);

  const goBoard = useCallback((): void => {
    nav('/', { replace: true });
    if (paneId !== 'main' && topicKey) {
      closePaneTab(tabId({ type: 'topic', key: topicKey }), paneId);
    }
  }, [nav, paneId, topicKey]);

  const goSearch = useCallback((): void => {
    nav('/search');
  }, [nav]);

  if (here) return null;

  const icon: React.ReactNode = view.tone === 'loading'
    ? <Loader2 className="arf-spin" aria-hidden="true" />
    : view.tone === 'warn'
      ? <Clock aria-hidden="true" />
      : view.tone === 'error'
        ? <AlertTriangle aria-hidden="true" />
        : <History aria-hidden="true" />;

  return (
    <div className="arf-wrap">
      <section
        className="arf"
        role={view.tone === 'error' ? 'alert' : 'status'}
        aria-live="polite"
        data-testid="archive-fetch"
        data-stage={view.stage}
      >
        <div className="arf-head">
          <span className={`arf-ic tone-${view.tone}`} aria-hidden="true">
            {icon}
          </span>
          <div className="arf-copy">
            <h2 className="arf-title">{view.title}</h2>
            {effectiveHint ? (
              <div className="arf-topic" data-testid="archive-fetch-topic">
                {effectiveHint.number !== null ? <TopicBadge number={effectiveHint.number} /> : null}
                {effectiveHint.title ? <span className="arf-topic-t">{effectiveHint.title}</span> : null}
              </div>
            ) : null}
            <p className="arf-desc">{view.detail}</p>
          </div>
        </div>
        <div className="arf-acts">
          {view.primaryAction === 'fetch' ? (
            <Button type="button" variant="brand" size="md" onClick={startFetch} data-testid="archive-fetch-btn">
              <Download aria-hidden="true" />
              <span>{view.primaryLabel}</span>
            </Button>
          ) : view.primaryAction === 'retry' ? (
            <Button type="button" variant="brand" size="md" onClick={startFetch} data-testid="archive-fetch-retry">
              <RefreshCw aria-hidden="true" />
              <span>{view.primaryLabel}</span>
            </Button>
          ) : null}
          {view.showBoardLink ? (
            <Button type="button" variant="secondary" size="md" onClick={goBoard} data-testid="archive-fetch-board">
              返回看板
            </Button>
          ) : null}
          {view.showSearchLink ? (
            <Button type="button" variant="quiet" size="md" onClick={goSearch} data-testid="archive-fetch-search">
              回到搜索
            </Button>
          ) : null}
        </div>
      </section>
    </div>
  );
};
