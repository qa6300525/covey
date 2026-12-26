import { keepPreviousData, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef } from 'react';
import type {
  ArchiveTopicResponse,
  RenameTopicResponse,
  OutboxRequest,
  OutboxResponse,
  ReportResponse,
  RoomResponse,
  SearchHit,
  SemanticSearchResponse,
  SettingsResponse,
  TidyResponse,
  StatsResponse,
  UsageResponse,
  SnapshotResponse,
  SnapshotTopic,
  SubagentDetailResponse,
  TurnView,
  TurnsResponse,
} from '@shared/api.interface';
import { fetchAllPeerSettings, fetchMe, fetchReport, fetchRoom, fetchSearch, fetchSettings, fetchStats, fetchSubagent, fetchTidy, fetchSnapshot, fetchTurns, fetchUsage, getLatestMe, isActionBurstWindow, postOutbox, postTopicArchive, postTopicTitle, ROOM_FIRST, type WorkbenchMe } from '@client/src/api/workbench';
import { isPeerTopic, peersOfMe, peerUrlForTopic, type PeerInfo } from '@client/src/api/peer';
import { mergeCollabs } from '@client/src/cv/collab';
import { adaptivePollMs, ASIDE_TURNS_MS, createPollBackoffController, subagentPollMs, type PollBackoffController, type TurnsUse } from '@client/src/cv/pollPlan';
import { applyPendingJoins } from '@client/src/cv/joinPlan';
import { askCounts, asks } from '@client/src/cv/projectData';
import { mergeOlderRoom, mergeRoomCatchUp, mergeRoomResponse, mergeTopicTurns, olderRoomBefore, roomNeedsCatchUp, type RoomWithFloor } from '@client/src/data/roomFloor';
import { isTopicSseConnected } from './use-turn-stream';
import { loadCachedSnapshot, saveCachedSnapshot } from '@client/src/data/snapCache';
import { dropOptimistic, postOutboxReconciled, putOptimistic, recheckAwaitingOps, shortOpWaitMs, trackOp, waitOutbox, watchAwaitingOps } from '@client/src/cv/sendOp';
import type { Optimistic } from '@client/src/cv/opTrack';
import { getSnapshotUpdatedAt, noteSyncFailure, reconcileSnapshotWithSyncMeta, setSnapshotUpdatedAt, useSnapshotUpdatedAt } from '@client/src/lib/syncMeta';

export { getSnapshotUpdatedAt as snapshotUpdatedAt, useSnapshotUpdatedAt };

/** 空闲时默认轮询间隔；运行中或刚发完指令/刚交互时立刻走最快档，静置/报错自动退避（有上限） */
export const POLL_MS = 2500;
export const FAST_TURNS_MS = 600;
export const DEGRADED_LIVE_TURNS_MS = 300;
export const SSE_RECONCILE_TURNS_MS = 15_000;
export const FAST_ROOM_MS = 800;
export const FAST_SNAPSHOT_MS = 1000;
const KEEP_MS = 30 * 60 * 1000;

export const ME_KEY = ['me'] as const;
export const SNAPSHOT_KEY = ['snapshot'] as const;

export type PollChannel = 'snapshot' | 'turns' | 'room';
const pollCtrls: Partial<Record<PollChannel, PollBackoffController>> = {};

/** v63 S2：拆分为 per-channel 独立退避控制器，避免 /snapshot 200/304 清零 /turns 5xx 的失败退避计数 */
export function getChannelPollCtrl(channel: PollChannel): PollBackoffController | null {
  const existing = pollCtrls[channel];
  if (existing) return existing;
  if (typeof createPollBackoffController === 'function') {
    const created = createPollBackoffController();
    pollCtrls[channel] = created;
    return created;
  }
  return null;
}

export function resetChannelPollCtrls(): void {
  delete pollCtrls.snapshot;
  delete pollCtrls.turns;
  delete pollCtrls.room;
}

function allPollCtrls(): PollBackoffController[] {
  const channels: PollChannel[] = ['snapshot', 'turns', 'room'];
  return channels.map((c) => getChannelPollCtrl(c)).filter((c): c is PollBackoffController => !!c);
}

const isDocHidden = (): boolean => typeof document !== 'undefined' && document.hidden;

let interactionWatchers = 0;
let stopInteractionWatch: (() => void) | null = null;
let watchedQueryClient: QueryClient | null = null;
let pendingWakeTimer: number | null = null;

function clearPendingWakeTimer(): void {
  if (pendingWakeTimer !== null && typeof window !== 'undefined') {
    window.clearTimeout(pendingWakeTimer);
    pendingWakeTimer = null;
  }
}

function refetchActiveQueries(includeSseTurns = false): void {
  if (!watchedQueryClient || isDocHidden()) return;
  void watchedQueryClient.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' });
  void watchedQueryClient.refetchQueries({
    queryKey: ['turns'],
    type: 'active',
    predicate: (q) => {
      if (includeSseTurns) return true;
      const tk = Array.isArray(q.queryKey) && typeof q.queryKey[1] === 'string' ? q.queryKey[1] : '';
      return !tk || !isTopicSseConnected(tk);
    },
  });
  void watchedQueryClient.refetchQueries({ queryKey: ROOM_KEY, type: 'active' });
}

function usePollInteractionWatcher(qc: QueryClient): void {
  useEffect(() => {
    if (typeof window === 'undefined' || typeof document === 'undefined') return undefined;
    watchedQueryClient = qc;
    interactionWatchers += 1;
    if (!stopInteractionWatch) {
      const onInteract = (): void => {
        const ctrls = allPollCtrls();
        if (!ctrls.length) return;
        let minWake: number | null = null;
        for (const ctrl of ctrls) {
          const d: number | null = ctrl.planInteractionWake(FAST_SNAPSHOT_MS);
          if (d !== null && (minWake === null || d < minWake)) minWake = d;
        }
        if (minWake === null || isDocHidden()) return;
        if (minWake === 0) {
          clearPendingWakeTimer();
          refetchActiveQueries();
        } else if (pendingWakeTimer === null) {
          pendingWakeTimer = window.setTimeout(() => {
            pendingWakeTimer = null;
            refetchActiveQueries();
          }, minWake);
        }
      };
      const onResume = (): void => {
        if (isDocHidden()) return;
        clearPendingWakeTimer();
        for (const ctrl of allPollCtrls()) {
          ctrl.resetFailures();
          ctrl.planInteractionWake(FAST_SNAPSHOT_MS);
        }
        refetchActiveQueries(true);
        if (typeof recheckAwaitingOps === 'function' && watchedQueryClient) {
          void recheckAwaitingOps(watchedQueryClient);
        }
      };
      const onPassiveActivity = (): void => {
        const ctrl = getChannelPollCtrl('snapshot');
        // 空闲态下持续打字/滚轮不反复重置时钟锁死 600ms/1000ms 高频轮询；仅已进入长退避（>=15s）时唤醒一次
        if (!ctrl || ctrl.getIdleMs() < 15_000) return;
        onInteract();
      };
      const stopAwaiting: (() => void) | null =
        typeof watchAwaitingOps === 'function' ? watchAwaitingOps(qc) : null;
      const passive: AddEventListenerOptions = { passive: true };
      document.addEventListener('pointerdown', onInteract, passive);
      document.addEventListener('keydown', onPassiveActivity, passive);
      document.addEventListener('wheel', onPassiveActivity, passive);
      document.addEventListener('touchstart', onInteract, passive);
      document.addEventListener('visibilitychange', onResume);
      window.addEventListener('online', onResume);
      stopInteractionWatch = () => {
        clearPendingWakeTimer();
        stopAwaiting?.();
        document.removeEventListener('pointerdown', onInteract);
        document.removeEventListener('keydown', onPassiveActivity);
        document.removeEventListener('wheel', onPassiveActivity);
        document.removeEventListener('touchstart', onInteract);
        document.removeEventListener('visibilitychange', onResume);
        window.removeEventListener('online', onResume);
      };
    }
    return () => {
      interactionWatchers = Math.max(0, interactionWatchers - 1);
      if (interactionWatchers === 0 && stopInteractionWatch) {
        stopInteractionWatch();
        stopInteractionWatch = null;
        watchedQueryClient = null;
      }
    };
  }, [qc]);
}

function computeAdaptiveInterval(channel: PollChannel, active: boolean, fastMs: number): number | false {
  const ctrl = getChannelPollCtrl(channel);
  const hidden: boolean = isDocHidden();
  const actionBurst: boolean = isActionBurstWindow();
  if (ctrl) {
    return ctrl.interval({ active, fastMs, baseMs: POLL_MS, hidden, actionBurst });
  }
  if (typeof adaptivePollMs === 'function') {
    return adaptivePollMs({ active, fastMs, baseMs: POLL_MS, hidden, actionBurst });
  }
  return active || actionBurst ? fastMs : POLL_MS;
}

/** 取快照：刚在网页上收进专项、Covey 新数据还没到的话题先挂到专项下（cv/joinPlan.ts），不闪回原处 */
const fetchSnapshotJoined = async ({ signal }: { signal?: AbortSignal } = {}): Promise<SnapshotResponse> => {
  try {
    const snap: SnapshotResponse = applyPendingJoins(
      await fetchSnapshot((peerOnly) => askCounts(asks(peerOnly, Date.now() / 1000)), signal),
    );
    getChannelPollCtrl('snapshot')?.recordFetchAt();
    if (typeof setSnapshotUpdatedAt === 'function') setSnapshotUpdatedAt();
    saveCachedSnapshot(snap);
    return snap;
  } catch (err) {
    getChannelPollCtrl('snapshot')?.recordFailure();
    if (typeof noteSyncFailure === 'function') noteSyncFailure(err);
    throw err;
  }
};
export const turnsKey = (key: string): readonly unknown[] => ['turns', key];

/** 当前登录的人（头像用）；取不到就是 null，页面画中性图标 */
export const useMe = () =>
  useQuery({ queryKey: ME_KEY, queryFn: () => fetchMe(), staleTime: Infinity, gcTime: Infinity, retry: 1 });

export const useSnapshot = () => {
  const qc: QueryClient = useQueryClient();
  usePollInteractionWatcher(qc);
  return useQuery<SnapshotResponse>({
    queryKey: SNAPSHOT_KEY,
    queryFn: ({ signal }) => fetchSnapshotJoined({ signal }),
    initialData: () => loadCachedSnapshot(),
    initialDataUpdatedAt: 0,
    structuralSharing: (oldData, newData) =>
      typeof reconcileSnapshotWithSyncMeta === 'function'
        ? reconcileSnapshotWithSyncMeta(oldData as SnapshotResponse | undefined, newData as SnapshotResponse)
        : newData,
    refetchInterval: (q) => {
      const d = q.state.data;
      const active = !!d && d.topics.some((t: SnapshotTopic) => t.state === '在做' || t.tone === 'running');
      return computeAdaptiveInterval('snapshot', active, FAST_SNAPSHOT_MS);
    },
    staleTime: 500,
    gcTime: KEEP_MS,
  });
};

/** 编号 → 话题（正文里 T12 链到它，避免数据机同号覆盖本机 T 号） */
export function useTopicByNumber(): Map<number, SnapshotTopic> {
  const { data } = useSnapshot();
  return useMemo(() => {
    const m = new Map<number, SnapshotTopic>();
    for (const t of data?.topics ?? []) if (t.number !== null && t.kind === 'topic' && !isPeerTopic(t.key)) m.set(t.number, t);
    return m;
  }, [data]);
}

let numbersFrom: SnapshotTopic[] | undefined;
let numbersSig = '';
let numbersMap: ReadonlyMap<number, string> = new Map<number, string>();
const NO_NUMBERS: ReadonlyMap<number, string> = new Map<number, string>();

/** 编号 → 话题 key 的表。同一份快照只算一次；编号和 key 都没变时还是原来那张表（同一个对象） */
export function topicNumbers(snap: SnapshotResponse): ReadonlyMap<number, string> {
  if (snap.topics === numbersFrom) return numbersMap;
  numbersFrom = snap.topics;
  const pairs: [number, string][] = [];
  let sig = '';
  for (const t of snap.topics) {
    if (t.number === null || t.kind !== 'topic' || isPeerTopic(t.key)) continue;
    pairs.push([t.number, t.key]);
    sig += `${t.number}:${t.key}|`;
  }
  if (sig !== numbersSig) {
    numbersSig = sig;
    numbersMap = new Map<number, string>(pairs);
  }
  return numbersMap;
}

/**
 * 编号 → 话题 key（正文里 T12 链到它）。只在话题增减、改号时才换一张表：
 * 每个 Markdown 块都订阅它，跟着整份快照走的话，有任务在跑时每秒都要把对话里所有 Markdown 重新解析一遍。
 * 自己不取数（enabled: false），快照由 useSnapshot 那一路刷新。
 */
export function useTopicKeyByNumber(): ReadonlyMap<number, string> {
  const { data } = useQuery<SnapshotResponse, Error, ReadonlyMap<number, string>>({
    queryKey: SNAPSHOT_KEY,
    queryFn: fetchSnapshotJoined,
    select: topicNumbers,
    enabled: false,
    gcTime: KEEP_MS,
  });
  return data ?? NO_NUMBERS;
}

/** 增量取数的起点：最大 seq；最近几轮里还有在跑/等回答的，从它前一轮开始，好让它的最终正文覆盖旧的 */
export function afterOf(prev: TurnsResponse | undefined): number | null {
  if (!prev || !prev.turns.length) return null;
  const turns: TurnView[] = prev.turns;
  const maxSeq: number = turns[turns.length - 1].seq;
  const live: TurnView | undefined = turns.slice(-5).find((t: TurnView) => t.status === 'running' || t.status === 'waiting');
  return live ? Math.min(maxSeq, live.seq - 1) : maxSeq;
}

/** 节点清单的内容签名（按 url + label 比较，避免 React Query 结构共享导致引用不等而反复失效设置缓存） */
function mePeersSig(me: WorkbenchMe | null | undefined): string {
  if (!me) return '';
  return peersOfMe(me)
    .map((p: PeerInfo) => `${p.url}=${p.label}`)
    .join('\n');
}

export async function fetchMerged(qc: QueryClient, key: string, signal?: AbortSignal, liveOnly = false): Promise<TurnsResponse> {
  const prevBefore: TurnsResponse | undefined = qc.getQueryData<TurnsResponse>(turnsKey(key));
  const after: number | null = afterOf(prevBefore);
  // since：排在在跑那一轮前面、后来才补全的行（你那一行的图后传上来）也要换新的；只按 after 取，它们要刷新页面才看得到（2026-11-28 T932）
  let res: TurnsResponse;
  try {
    res = await fetchTurns(key, after, prevBefore?.cursor ?? null, signal, liveOnly && after !== null);
    getChannelPollCtrl('turns')?.recordFetchAt();
  } catch (err) {
    getChannelPollCtrl('turns')?.recordFailure();
    throw err;
  }
  // 仅当 /api/me 返回的节点清单内容真正变化时（如新接入节点或配置机名更新），才同步 ME_KEY 并触发一次设置刷新
  const latestMe = getLatestMe();
  const cachedMe = qc.getQueryData<WorkbenchMe>(ME_KEY);
  if (latestMe && mePeersSig(latestMe) !== mePeersSig(cachedMe)) {
    qc.setQueryData<WorkbenchMe>(ME_KEY, latestMe);
    void qc.invalidateQueries({ queryKey: PEER_SETTINGS_KEY });
  }
  // v63 S5：返回后重读最新缓存（而非使用 await 前的旧闭包 prevBefore），避免并发或 SSE 直推写入被旧快照覆写
  const prev: TurnsResponse | undefined = qc.getQueryData<TurnsResponse>(turnsKey(key)) ?? prevBefore;
  const running = res.topic.tone === 'running' || res.topic.state === '在做';
  if (!prev) return res;
  if (after === null) {
    // 首屏全量加载期间若 SSE 已提前写入运行轮，合并保留而非直接覆写丢失
    const hasFreshLive = prev.turns.some((t: TurnView) => t.status === 'running' && t.live_seq != null);
    if (!hasFreshLive) return res;
    const mergedFirst = mergeTopicTurns(prev.turns, res.turns, 0, prevBefore?.turns ?? [], running, { truncated: res.truncated, maxSeq: res.max_seq });
    return { ...res, turns: mergedFirst };
  }
  // 若服务端轮数回退（edit_resend / 回退），整份重拉，不保留已被删掉的旧轮次
  if (res.topic.round < prev.topic.round) {
    return fetchTurns(key, null, null, signal, false);
  }
  const turns: TurnView[] = mergeTopicTurns(prev.turns, res.turns, after, prevBefore?.turns, running, { truncated: res.truncated, maxSeq: res.max_seq });
  // 保留 SSE 已推进的更新 progress.live_stage / heartbeat_at，防止慢通道 topics 表覆盖阶段条倒跳
  const prevProg = prev.topic.progress;
  const resProg = res.topic.progress;
  const keepNewerProgress = running && prevProg?.heartbeat_at && (!resProg?.heartbeat_at || prevProg.heartbeat_at > resProg.heartbeat_at);
  const topic = keepNewerProgress
    ? {
        ...res.topic,
        progress: {
          ...(resProg ?? {}),
          ...(prevProg.live_stage ? { live_stage: prevProg.live_stage } : {}),
          heartbeat_at: prevProg.heartbeat_at,
          ...(prevProg.process_alive !== undefined ? { process_alive: prevProg.process_alive } : {}),
          ...(prevProg.retry !== undefined ? { retry: prevProg.retry } : {}),
          ...(prevProg.failover !== undefined ? { failover: prevProg.failover } : {}),
        },
      }
    : res.topic;
  // v31：协作增量只带还开着的和最近动过的：按 key 合并进上一份；live_only 快路径保留既有 memory/outbox/collabs
  const collabs = prev.collabs || res.collabs ? mergeCollabs(prev.collabs, res.collabs) : undefined;
  const outbox = liveOnly && !res.outbox.length && prev.outbox.length ? prev.outbox : res.outbox;
  const memory = liveOnly && !res.memory && prev.memory ? prev.memory : res.memory;
  return { ...res, topic, turns, outbox, ...(collabs?.length ? { collabs } : {}), ...(memory ? { memory } : {}) };
}

/** 一个话题的对话：合并进每话题自己的缓存；没有缓存时先拿快照里的头部当占位，不出骨架。use 见 cv/pollPlan.ts 的 TurnsUse */
export function useTurns(key: string, use: TurnsUse = 'full', opts?: { sseConnected?: boolean; sseDegraded?: boolean }) {
  const qc: QueryClient = useQueryClient();
  usePollInteractionWatcher(qc);
  const sseConnected: boolean = opts?.sseConnected === true;
  const sseDegraded: boolean = opts?.sseDegraded === true;
  return useQuery<TurnsResponse>({
    queryKey: turnsKey(key),
    queryFn: ({ signal }) => fetchMerged(qc, key, signal, sseDegraded),
    enabled: use !== 'off',
    refetchInterval: (q) => {
      if (use === 'aside') return isDocHidden() ? false : ASIDE_TURNS_MS;
      const d = q.state.data;
      const active =
        !!d &&
        (d.topic.state === '在做' ||
          d.topic.tone === 'running' ||
          d.turns.some((t: TurnView) => t.status === 'running') ||
          d.outbox.some((o) => o.state === 'new'));
      if (sseConnected) {
        return isDocHidden() ? false : SSE_RECONCILE_TURNS_MS;
      }
      const fastMs = active && sseDegraded ? DEGRADED_LIVE_TURNS_MS : FAST_TURNS_MS;
      return computeAdaptiveInterval('turns', active, fastMs);
    },
    staleTime: 400,
    gcTime: KEEP_MS,
    placeholderData: (prev: TurnsResponse | undefined): TurnsResponse | undefined => {
      if (prev && prev.topic.key === key) return prev;
      const snap: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === key);
      if (!t) return undefined;
      return { topic: { ...t, workspace: '', project_title: null }, turns: [], question: null, outbox: [] };
    },
  });
}

export const ROOM_KEY = ['room'] as const;
/**
 * 大厅（不给 project）或专项页负责人对话（T1144）的那一份：专项的单独一份缓存，有自己的游标、往上翻，服务端只回这个专项的部分。
 * 键以 ROOM_KEY 开头：按 ROOM_KEY 刷新、作废、停取时连专项的几份一起
 */
export const roomKey = (project?: string | null): readonly unknown[] => (project ? [...ROOM_KEY, 'project', project] : ROOM_KEY);

/** 拉取房间（首屏或增量），当增量被服务端截断且可能存在中间缺段时自动补拉最近一页对齐防断层 */
async function fetchAndMergeRoom(
  qc: QueryClient,
  key: readonly unknown[],
  project: string | null,
  signal?: AbortSignal,
): Promise<RoomWithFloor> {
  const prev: RoomWithFloor | undefined = qc.getQueryData<RoomWithFloor>(key);
  const after: string | null = prev?.cursor ?? null;
  const res: RoomResponse = await fetchRoom(after, after ? { project, signal } : { limit: ROOM_FIRST, project, signal });
  const cur: RoomWithFloor | undefined = qc.getQueryData<RoomWithFloor>(key) ?? prev;
  if (after && cur && typeof roomNeedsCatchUp === 'function' && roomNeedsCatchUp(cur, res)) {
    const full: RoomResponse = await fetchRoom(null, { limit: ROOM_FIRST, project, signal });
    const latest: RoomWithFloor | undefined = qc.getQueryData<RoomWithFloor>(key) ?? cur;
    return typeof mergeRoomCatchUp === 'function'
      ? mergeRoomCatchUp(latest, res, full)
      : mergeRoomResponse(latest, full);
  }
  return after
    ? mergeRoomResponse(cur, res)
    : mergeRoomResponse(cur, res, { full: true });
}

/** 大厅的几路轮次：按 cursor 增量取，按 key 合并（同一轮的新内容覆盖旧的），发件取最新的。第一次只取最近 ROOM_FIRST 条（K3），往上翻再取。
 * project：专项页的负责人对话只取这个专项的（T1144） */
export function useRoomTurns(enabled = true, project: string | null = null) {
  const qc: QueryClient = useQueryClient();
  usePollInteractionWatcher(qc);
  const key: readonly unknown[] = roomKey(project);
  return useQuery<RoomWithFloor>({
    queryKey: key,
    queryFn: async ({ signal }): Promise<RoomWithFloor> => {
      try {
        const merged: RoomWithFloor = await fetchAndMergeRoom(qc, key, project, signal);
        getChannelPollCtrl('room')?.recordFetchAt();
        return merged;
      } catch (err) {
        getChannelPollCtrl('room')?.recordFailure();
        throw err;
      }
    },
    enabled,
    refetchInterval: (q) => {
      const d = q.state.data;
      const runningInSnap: boolean = (() => {
        const snap: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
        if (!snap) return false;
        const busy = (t: SnapshotTopic): boolean => t.state === '在做' || t.tone === 'running';
        return project
          ? snap.topics.some((t: SnapshotTopic) => t.kind === 'lead' && t.project_key === project && busy(t))
          : snap.topics.some((t: SnapshotTopic) => (t.kind === 'butler' || t.kind === 'lead') && busy(t));
      })();
      const active =
        runningInSnap ||
        (!!d &&
          (d.turns.some((t: TurnView) => t.status === 'running') ||
            d.outbox.some((o) => o.state === 'new')));
      return computeAdaptiveInterval('room', active, FAST_ROOM_MS);
    },
    staleTime: 2000,
    gcTime: KEEP_MS,
    placeholderData: keepPreviousData,
  });
}

/** 大厅（或专项页的负责人对话，T1144）往上翻到顶：取更早的一段（K3） */
const roomOlder = new Map<string, Promise<boolean>>();
export function loadOlderRoom(qc: QueryClient, project: string | null = null): Promise<boolean> {
  const id: string = project ?? '';
  const inFlight: Promise<boolean> | undefined = roomOlder.get(id);
  if (inFlight) return inFlight;
  const key: readonly unknown[] = roomKey(project);
  const run = async (): Promise<boolean> => {
    const cur: RoomWithFloor | undefined = qc.getQueryData<RoomWithFloor>(key);
    if (!cur || cur.has_more !== true) return false;
    const before: number | null = olderRoomBefore(cur);
    if (before === null) {
      qc.setQueryData<RoomWithFloor>(key, (c: RoomWithFloor | undefined) => (c ? { ...c, has_more: false } : c));
      return false;
    }
    const res: RoomResponse = await fetchRoom(null, { limit: ROOM_FIRST, before, project });
    qc.setQueryData<RoomWithFloor>(key, (c: RoomWithFloor | undefined) => mergeOlderRoom(c, res));
    return res.turns.length > 0;
  };
  const p: Promise<boolean> = run().catch(() => false).finally(() => roomOlder.delete(id));
  roomOlder.set(id, p);
  return p;
}

/** 预取大厅对话（点「大厅」前或冷启动后静默拉取，先切再加载） */
export function prefetchRoom(qc: QueryClient): void {
  void qc.prefetchQuery({
    queryKey: ROOM_KEY,
    queryFn: ({ signal }): Promise<RoomWithFloor> => fetchAndMergeRoom(qc, ROOM_KEY, null, signal),
    staleTime: 5000,
    gcTime: KEEP_MS,
  });
}

/** 预取专项页负责人对话（悬停专项卡片/列表项时静默拉取） */
export function prefetchProjectRoom(qc: QueryClient, project: string): void {
  if (!project) return;
  const key: readonly unknown[] = roomKey(project);
  void qc.prefetchQuery({
    queryKey: key,
    queryFn: ({ signal }): Promise<RoomWithFloor> => fetchAndMergeRoom(qc, key, project, signal),
    staleTime: 5000,
    gcTime: KEEP_MS,
  });
}

/** 鼠标移上去、手指一按就先取，点进去时已经在缓存里 */
export function prefetchTurns(qc: QueryClient, key: string): void {
  if (!key) return;
  void qc.prefetchQuery({ queryKey: turnsKey(key), queryFn: ({ signal }) => fetchMerged(qc, key, signal), staleTime: 5000, gcTime: KEEP_MS });
}

const WARMUP_MAX = 3;

/** 首屏轻量预取：只预热大厅/设置与最多 WARMUP_MAX 个首屏话题各一次；重型统计/整理按需加载，避免后台轮询放大请求 */
export function useWarmup(): void {
  const qc: QueryClient = useQueryClient();
  const { data } = useSnapshot();
  const hasData: boolean = Boolean(data);
  const butlerKey: string = data?.butler_key ?? '';
  const warmedKeys = useRef<Set<string>>(new Set());
  const tabsWarmed = useRef<boolean>(false);
  useEffect(() => {
    if (!hasData || tabsWarmed.current) return undefined;
    tabsWarmed.current = true;
    const t1: number = window.setTimeout(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (butlerKey) prefetchRoom(qc);
      void qc.prefetchQuery({ queryKey: SETTINGS_KEY, queryFn: fetchSettings, staleTime: 30000, gcTime: KEEP_MS });
      void qc.prefetchQuery({ queryKey: PEER_SETTINGS_KEY, queryFn: fetchAllPeerSettings, staleTime: 30000, gcTime: KEEP_MS });
    }, 300);
    return () => {
      window.clearTimeout(t1);
    };
  }, [hasData, butlerKey, qc]);
  const candidates = useMemo(() => {
    const ts: SnapshotTopic[] = [...(data?.topics ?? [])].sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at);
    // 管家不预取：大厅走 /api/room（上面 prefetchRoom 已经取了）
    const ts2: SnapshotTopic[] = ts.filter((t: SnapshotTopic) => t.kind !== 'butler');
    const hot: SnapshotTopic[] = ts2.filter((t: SnapshotTopic) => t.state === '等你' || t.state === '在做' || t.unseen);
    const rest: SnapshotTopic[] = ts2.filter((t: SnapshotTopic) => !hot.includes(t)).slice(0, WARMUP_MAX);
    return [...hot, ...rest].slice(0, WARMUP_MAX).map((t: SnapshotTopic) => t.key);
  }, [data]);
  useEffect(() => {
    if (typeof document !== 'undefined' && document.hidden) return undefined;
    const due: string[] = candidates.filter((key: string) => key && !warmedKeys.current.has(key));
    if (!due.length) return undefined;
    const timers: number[] = due.map((key: string, i: number) =>
      window.setTimeout(() => {
        if (typeof document !== 'undefined' && document.hidden) return;
        warmedKeys.current.add(key);
        prefetchTurns(qc, key);
      }, 250 * i),
    );
    return () => timers.forEach((t: number) => window.clearTimeout(t));
  }, [candidates, qc]);
}

/** 子 Agent 详情：在做 3 秒一次，结束后补取一小会儿就停（cv/pollPlan.ts 的 subagentPollMs） */
export const useSubagent = (threadId: string) =>
  useQuery<SubagentDetailResponse>({
    queryKey: ['subagent', threadId],
    queryFn: () => fetchSubagent(threadId),
    enabled: !!threadId,
    refetchInterval: (q) => subagentPollMs(q.state.data?.card, Date.now() / 1000),
    staleTime: 1500,
    gcTime: KEEP_MS,
  });

/** 归档或取消归档话题（乐观更新快照，跨设备同步） */
export function useArchiveTopic() {
  const qc: QueryClient = useQueryClient();
  return useMutation<ArchiveTopicResponse, Error, { key: string; archived: boolean }, { prev: SnapshotResponse | undefined }>({
    mutationFn: ({ key, archived }) => postTopicArchive(key, archived),
    onMutate: async ({ key, archived }) => {
      await qc.cancelQueries({ queryKey: SNAPSHOT_KEY });
      const prev: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
      if (prev) {
        qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, {
          ...prev,
          topics: prev.topics.map((t: SnapshotTopic) => (t.key === key ? { ...t, archived: archived || undefined } : t)),
        });
      }
      return { prev };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, ctx.prev);
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
    },
  });
}

/** 重命名话题（乐观更新快照，跨设备同步） */
export function useRenameTopic() {
  const qc: QueryClient = useQueryClient();
  return useMutation<RenameTopicResponse, Error, { key: string; title: string }, { prev: SnapshotResponse | undefined }>({
    mutationFn: ({ key, title }) => postTopicTitle(key, title),
    onMutate: async ({ key, title }) => {
      await qc.cancelQueries({ queryKey: SNAPSHOT_KEY });
      const prev: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
      const clean: string = title.replace(/\s+/gu, ' ').trim().slice(0, 120);
      if (prev && clean) {
        qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, {
          ...prev,
          topics: prev.topics.map((t: SnapshotTopic) => (t.key === key ? { ...t, title: clean } : t)),
        });
      }
      return { prev };
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, ctx.prev);
    },
    onSettled: (_data, _err, vars) => {
      void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
      void qc.invalidateQueries({ queryKey: turnsKey(vars.key) });
      void qc.invalidateQueries({ queryKey: ['search'] });
    },
  });
}

export const useSearch = (q: string) =>
  useQuery<SearchHit[]>({
    queryKey: ['search', q],
    queryFn: () => fetchSearch(q),
    enabled: q.trim().length > 0,
    placeholderData: keepPreviousData,
    staleTime: 10000,
  });

const SEMANTIC_WAIT_FIRST_MS = 10000;
const SEMANTIC_WAIT_TOTAL_MS = 30000;

export const useSemanticSearch = (q: string, { enabled = true }: { enabled?: boolean } = {}) => {
  const trimmed: string = q.trim();
  const isTopicNumber: boolean = /^t\s*\d{1,6}$/iu.test(trimmed);
  return useQuery<SemanticSearchResponse>({
    queryKey: ['semantic-search', trimmed],
    queryFn: async ({ signal }): Promise<SemanticSearchResponse> => {
      const opId: string = newOpId();
      const deadline: number = Date.now() + SEMANTIC_WAIT_TOTAL_MS;
      const first = await postOutbox(
        { op_id: opId, kind: 'semantic_search', payload: { query: trimmed, limit: 8 } },
        { waitMs: SEMANTIC_WAIT_FIRST_MS, signal },
      );
      let state = first.state;
      let message = first.message ?? '';
      if (state !== 'done' && state !== 'failed') {
        const st = await waitOutbox(opId, { ms: Math.max(0, deadline - Date.now()), signal });
        if (!st || (st.state !== 'done' && st.state !== 'failed')) {
          return { query: trimmed, hits: [], scanned: 0, degraded: '语义搜索超时，请稍后重试' };
        }
        state = st.state;
        message = st.message ?? '';
      }
      if (state === 'failed') {
        return { query: trimmed, hits: [], scanned: 0, degraded: message || '语义搜索失败' };
      }
      try {
        const parsed = JSON.parse(message) as SemanticSearchResponse;
        return {
          query: parsed.query || trimmed,
          hits: Array.isArray(parsed.hits) ? parsed.hits : [],
          scanned: typeof parsed.scanned === 'number' ? parsed.scanned : 0,
          ...(parsed.degraded ? { degraded: parsed.degraded } : {}),
        };
      } catch {
        return { query: trimmed, hits: [], scanned: 0, degraded: '语义搜索结果格式异常' };
      }
    },
    enabled: enabled && trimmed.length >= 2 && !isTopicNumber,
    staleTime: 60000,
    retry: false,
  });
};

export const useSendOutbox = () => {
  const qc: QueryClient = useQueryClient();
  return useMutation<OutboxResponse, Error, OutboxRequest, { mark: Optimistic | null }>({
    onMutate: (vars: OutboxRequest) => ({ mark: putOptimistic(qc, vars) }),
    mutationFn: (body: OutboxRequest) => {
      const waitMs: number = shortOpWaitMs(body.kind);
      const opts = waitMs > 0 ? { waitMs } : undefined;
      return typeof postOutboxReconciled === 'function' ? postOutboxReconciled(body, opts) : postOutbox(body, opts);
    },
    retry: false,
    onError: (_err, _vars, ctx) => {
      if (ctx?.mark) dropOptimistic(qc, ctx.mark);
    },
    onSuccess: (res: OutboxResponse, vars: OutboxRequest, ctx) => {
      if (vars.kind !== 'seen') {
        for (const ctrl of allPollCtrls()) ctrl.noteInteraction(FAST_SNAPSHOT_MS);
      }
      // 交由 trackOp 统一接管（若 POST?wait_ms 已带回终态回执则免二次 GET 并立即按 pullPlan 拉取，不再与过早 invalidateQueries 撞车双拉）
      void trackOp(qc, vars, { initialResult: res, mark: ctx?.mark ?? null });
    },
  });
};

export function newOpId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/** 不在乎结果的一次性发件（seen）：失败了也不打扰 */
export function postOutboxQuiet(body: OutboxRequest): void {
  postOutbox(body).catch(() => undefined);
}

export const useStats = () =>
  useQuery<StatsResponse>({ queryKey: ['stats'], queryFn: fetchStats, refetchInterval: 15000, staleTime: 10000, gcTime: KEEP_MS, placeholderData: keepPreviousData });

/** v26：按天的用量。Covey 每分钟推一次，这里一分钟取一次 */
export const useUsage = () =>
  useQuery<UsageResponse | null>({ queryKey: ['usage'], queryFn: fetchUsage, refetchInterval: 60000, staleTime: 30000, gcTime: KEEP_MS, placeholderData: keepPreviousData });

export const useReport = (key: string, opts?: { live?: boolean }) =>
  useQuery<ReportResponse>({
    queryKey: ['report', key],
    queryFn: () => fetchReport(key),
    enabled: !!key,
    refetchInterval: opts?.live ? 10000 : false,
    staleTime: 5000,
    gcTime: KEEP_MS,
  });

export const SETTINGS_KEY = ['settings'] as const;
export const PEER_SETTINGS_KEY = ['settings', 'peer'] as const;
/** 看得见设置会变的地方开着时多久取一次 */
export const SETTINGS_LIVE_MS = 10000;
/** 别处读设置（开新话题的模型目录、斜杠命令、能做哪些操作、飞书链接）：挂上时离上次取过这么久才再取，不定时拉 */
export const SETTINGS_STALE_MS = 60000;

/** v7 设置。全站十几处在读，以前每处都带每 10 秒拉一次，外壳常驻就等于全站一直在拉；现在平时不定时拉，挂上时旧了才取。
 * live：设置页、换配置/开新话题的面板、邀请模型的面板、@ 候选开着时传 true（模型可用的小绿点在设置里），
 * 这时每 SETTINGS_LIVE_MS 取一次，打开那一下旧了就马上取。设置页改完另外隔 1.5 秒、4 秒各拉一次（见 Settings.tsx） */
export function useSettings(live = false) {
  const qc: QueryClient = useQueryClient();
  const q = useQuery<SettingsResponse | null>({
    queryKey: SETTINGS_KEY,
    queryFn: fetchSettings,
    refetchInterval: live ? SETTINGS_LIVE_MS : false,
    staleTime: live ? SETTINGS_LIVE_MS : SETTINGS_STALE_MS,
    gcTime: KEEP_MS,
    placeholderData: keepPreviousData,
  });
  // 挂着的组件从不看到看（面板打开）：useQuery 不会因为换了 staleTime 就去取，这里补一下（正在取的不会再发一次）
  useEffect(() => {
    if (live) void qc.prefetchQuery({ queryKey: SETTINGS_KEY, queryFn: fetchSettings, staleTime: SETTINGS_LIVE_MS, gcTime: KEEP_MS });
  }, [live, qc]);
  return q;
}

/** 所有副节点（按最近同步降序，兼容旧后端仅返回单 peer） */
export function usePeers(): PeerInfo[] {
  const { data: me } = useMe();
  return useMemo(() => peersOfMe(me), [me]);
}

/** 全部数据机的设置快照映射（url -> SettingsResponse | null；只用于开新话题/换配置的工作区和模型目录，不混入本机设置页） */
export function useAllPeerSettings(live = false) {
  const qc: QueryClient = useQueryClient();
  const peers = usePeers();
  const enabled: boolean = peers.length > 0;
  const q = useQuery<Record<string, SettingsResponse | null>>({
    queryKey: PEER_SETTINGS_KEY,
    queryFn: fetchAllPeerSettings,
    enabled,
    refetchInterval: enabled && live ? SETTINGS_LIVE_MS : false,
    staleTime: live ? SETTINGS_LIVE_MS : SETTINGS_STALE_MS,
    gcTime: KEEP_MS,
    placeholderData: keepPreviousData,
  });
  useEffect(() => {
    if (enabled && live) void qc.prefetchQuery({ queryKey: PEER_SETTINGS_KEY, queryFn: fetchAllPeerSettings, staleTime: SETTINGS_LIVE_MS, gcTime: KEEP_MS });
  }, [enabled, live, qc]);
  return q;
}

/** 指定数据机的设置快照（不传 peerUrl 时取首台，兼容旧调用） */
export function usePeerSettings(live = false, peerUrl?: string) {
  const peers = usePeers();
  const allQ = useAllPeerSettings(live);
  const targetUrl: string | undefined = peerUrl ?? peers[0]?.url;
  const data: SettingsResponse | null | undefined = targetUrl ? (allQ.data?.[targetUrl] ?? null) : null;
  return { ...allQ, data };
}

/** 按话题归属取对应机器的设置（换配置、斜杠命令、@模型用） */
export function useSettingsForTopic(topicKey?: string | null, live = false) {
  const peerUrl: string | undefined = peerUrlForTopic(topicKey);
  const peer: boolean = !!peerUrl;
  const localQ = useSettings(live && !peer);
  const peerQ = usePeerSettings(live && peer, peerUrl);
  return peer ? peerQ : localQ;
}

export const TIDY_KEY = ['tidy'] as const;
/** v16 整理专项的建议：看板上每 10 秒拉一次；点完按钮另外隔 1.5 秒、4 秒各拉一次（见 Tidy.tsx） */
export const useTidy = () =>
  useQuery<TidyResponse>({ queryKey: TIDY_KEY, queryFn: fetchTidy, refetchInterval: 10000, staleTime: 5000, gcTime: KEEP_MS, placeholderData: keepPreviousData });
