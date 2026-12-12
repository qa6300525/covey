import { useCallback, useEffect, useMemo } from 'react';
import { replaceEqualDeep, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { RoomResponse, RoomRoleFilter, RoomScopeKind, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnView, TurnsResponse } from '@shared/api.interface';
import {
  fetchRoom,
  fetchTurns,
  getLatestMe,
  ROOM_FIRST,
  ROOM_FIRST_PHONE,
  ROOM_PAGE,
  TURNS_FIRST,
  TURNS_FIRST_PHONE,
  TURNS_PAGE,
  type Intent,
  type RoomWire,
  type TurnsWire,
  type WorkbenchMe,
} from '@client/src/api/workbench';
import { peersOfMe, type PeerInfo } from '@client/src/api/peer';
import { bootRoom, rememberRoom } from '@client/src/data/snapCache';
import { hasOlder, mergeRoomInc, mergeRoomOlder, mergeRoomPollResult, mergeTurnsInc, mergeTurnsOlder, olderRoomBefore, olderTurnsBefore, resolveRoomPollStrategy, roomNeedsFullRefetch } from '@client/src/data/feedPage';
import { overlayTurns, pendingOps, type PendingOp } from '@client/src/data/pendingOps';
import { useFrozenExternalStore, usePaneActive, usePaneTier, type PaneTier } from '@client/src/lib/keepAlive';
import { panePollInterval, trackFocusedQueryKey, UNFOCUSED_POLL_MS } from '@client/src/data/snapshotMerge';
import { isRunningTurn } from '@client/src/cv/lib';
import { useIsDesktop } from './use-breakpoint';
import { POLL_MS, SLOW_POLL_MS, KEEP_MS, SNAPSHOT_KEY, quietWhenHidden, turnsKey, roomKey, type RoomQuerySpec } from './query-shared';
import { ME_KEY, PEER_SETTINGS_KEY } from './use-peer-data';

export { panePollInterval, UNFOCUSED_POLL_MS };

function useTrackFocusedQuery(queryKey: readonly unknown[], activeFocused: boolean): void {
  const sig: string = JSON.stringify(queryKey);
  useEffect(() => (activeFocused ? trackFocusedQueryKey(sig) : undefined), [sig, activeFocused]);
}

/** 增量取数的起点：最大 seq；最近几轮里还有在跑/等回答的，从它前一轮开始，好让它的最终正文覆盖旧的 */
export function afterOf(prev: TurnsResponse | undefined): number | null {
  if (!prev || !prev.turns.length) return null;
  const turns: TurnView[] = prev.turns;
  const maxSeq: number = turns[turns.length - 1].seq;
  const live: TurnView | undefined = turns.slice(-5).find((t: TurnView) => isRunningTurn(t) || t.status === 'waiting');
  return live ? Math.min(maxSeq, live.seq - 1) : maxSeq;
}

/**
 * 话题轮次、大厅增量的游标：不放进缓存的数据里（T1081：以前在缓存里，每次都变，对话区每 1–2 秒整段重画），挂在“落进缓存的那份数据对象”上
 * （WeakMap）。取回来的结果被丢掉（cancelQueries 撤回）时缓存里还是旧对象、拿到的还是旧游标，这段变化下次照样取得到；
 * 结构共享沿用了旧对象时把新游标挪到它上面（keepCursor）。缓存被别处 setQueryData 换成新对象时没有游标：下次按 after 取（大厅取最近一段再并），不丢
 */
const cursors = new WeakMap<object, string | null>();

const cursorOf = (d: unknown): string | null => (d && typeof d === 'object' ? (cursors.get(d) ?? null) : null);

function withCursor<T extends object>(d: T, c: string | null): T {
  cursors.set(d, c);
  return d;
}

/** 结构共享（同 react-query 默认）之后，游标跟着真正进缓存的那个对象走 */
export function keepCursor(old: unknown, next: unknown): unknown {
  const r: unknown = replaceEqualDeep(old, next);
  if (r !== next && r && typeof r === 'object' && next && typeof next === 'object' && cursors.has(next)) cursors.set(r, cursors.get(next) ?? null);
  return r;
}

/**
 * 页面打开以后从服务端取过轮次的话题。没取过却已经有缓存的，是冷启动时从本地快照（IndexedDB）放进来的上次的尾巴：里面可能还有
 * 关页面之后服务端删掉的“在跑”行，按 after 取增量带不回删除，所以第一次取最近一段、整份换掉它
 */
const fetchedTopics = new Set<string>();

/** 节点清单的内容签名（按 url + label 比较，避免 React Query 结构共享导致引用不等而反复失效设置缓存） */
function mePeersSig(me: WorkbenchMe | null | undefined): string {
  if (!me) return '';
  return peersOfMe(me)
    .map((p: PeerInfo) => `${p.url}=${p.label}`)
    .join('\n');
}

/** 取一个话题的轮次：有缓存就按 after（和 since 游标）取增量并进去；没有、或缓存是冷启动放进来的，取最近 limit 轮（K2，旧服务端回 200 轮） */
export async function fetchMerged(
  qc: QueryClient, key: string, o: { limit?: number; intent?: Intent; signal?: AbortSignal } = {},
): Promise<TurnsWire> {
  const prev: TurnsWire | undefined = qc.getQueryData<TurnsWire>(turnsKey(key));
  const seeded: boolean = !!prev && !fetchedTopics.has(key);
  const after: number | null = seeded ? null : afterOf(prev);
  // since：排在在跑那一轮前面、后来才补全的行（你那一行的图后传上来）也要换新的；只按 after 取，它们要刷新页面才看得到（2026-11-28 T932）
  const res: TurnsWire = await fetchTurns(key, after, prev && !seeded ? cursorOf(prev) : null, {
    intent: o.intent ?? (prev ? 'poll' : 'user'),
    ...(o.signal ? { signal: o.signal } : {}),
    ...(after === null ? { limit: o.limit ?? TURNS_FIRST } : {}),
  });
  // 仅当 /api/me 返回的节点清单内容真正变化时（如新接入节点或配置机名更新），才同步 ME_KEY 并触发一次设置刷新
  const latestMe: WorkbenchMe | null = getLatestMe();
  const cachedMe: WorkbenchMe | undefined = qc.getQueryData<WorkbenchMe>(ME_KEY);
  if (latestMe && mePeersSig(latestMe) !== mePeersSig(cachedMe)) {
    qc.setQueryData<WorkbenchMe>(ME_KEY, latestMe);
    void qc.invalidateQueries({ queryKey: PEER_SETTINGS_KEY });
  }
  fetchedTopics.add(key);
  const merged: TurnsWire = seeded
    ? mergeTurnsInc(undefined, res)
    : mergeTurnsInc(qc.getQueryData<TurnsWire>(turnsKey(key)) ?? prev, res);
  // 用原始服务端轮次与发件箱回执回收已收敛的 pendingOps（绝不对照已叠加视图）
  pendingOps.reconcileTurns(key, merged);
  return withCursor(merged, res.cursor ?? null);
}

const NOOP_UNSUB = (): void => undefined;
const NO_OPS: readonly PendingOp[] = [];

function isNotFoundError(err: unknown): boolean {
  return (err as { response?: { status?: number } } | null)?.response?.status === 404;
}

/** 一个话题的对话：合并进每话题自己的缓存；没有缓存时先拿快照里的头部当占位，不出骨架。enabled=false 不取（大厅不读管家的轮次） */
export function useTurns(key: string, enabled = true) {
  const qc: QueryClient = useQueryClient();
  const live: boolean = usePaneActive();
  const tier: PaneTier = usePaneTier();
  // 手机慢一拍（在跑 2 秒、安静 5 秒），电脑聚焦 1 秒/2 秒，非聚焦可见在跑 2.8 秒、安静停定时轮询改随快照变化按需刷新
  const phone: boolean = !useIsDesktop();
  const qk: readonly unknown[] = useMemo(() => turnsKey(key), [key]);
  useTrackFocusedQuery(qk, enabled && !!key && live && tier === 'focused');
  const subscribe = useCallback(
    (cb: () => void) => (key ? pendingOps.subscribeTopicOverlay(key, cb) : NOOP_UNSUB),
    [key],
  );
  const topicOps: readonly PendingOp[] = useFrozenExternalStore(
    subscribe,
    () => (key ? pendingOps.topicOverlayOps(key) : NO_OPS),
    () => (key ? pendingOps.topicOverlayOps(key) : NO_OPS),
  );
  const firstLimit: number = phone ? TURNS_FIRST_PHONE : TURNS_FIRST;
  const q = useQuery<TurnsWire>({
    queryKey: qk,
    queryFn: () => fetchMerged(qc, key, { limit: firstLimit }),
    structuralSharing: keepCursor,
    enabled: enabled && !!key && live,
    retry: (failureCount: number, error: unknown): boolean => (isNotFoundError(error) ? false : failureCount < 1),
    ...quietWhenHidden(live),
    refetchInterval: (query): number | false => {
      if (query.state.status === 'error' && !query.state.data && isNotFoundError(query.state.error)) return false;
      return panePollInterval(tier, Boolean(query.state.data?.turns.some(isRunningTurn)), phone, POLL_MS, SLOW_POLL_MS);
    },
    staleTime: (query): number => (query.state.data?.turns.some(isRunningTurn) ? 500 : 15_000),
    gcTime: KEEP_MS,
    placeholderData: (prev: TurnsWire | undefined): TurnsWire | undefined => {
      if (prev && prev.topic?.key === key) return prev;
      const snap: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === key);
      if (!t) return undefined;
      return { topic: { ...t, workspace: '', project_title: null }, turns: [], question: null, outbox: [] };
    },
  });
  const data: TurnsWire | undefined = useMemo(() => overlayTurns(q.data, topicOps), [q.data, topicOps]);
  return useMemo(() => (data === q.data ? q : { ...q, data }), [q, data]);
}

/** 往上翻加载更早一页的结果：已拉到新数据、没有更早了，或请求失败 */
export type OlderLoadStatus = 'loaded' | 'empty' | 'error';

/** 往上翻到顶：取更早的一段并进缓存（K2）。untilSeq：一直取到这一轮也在里面（跳到 ?seq= 那一轮）。
 *  同一个话题同时只取一份；旧服务端（没有 has_more）不取 */
const olderInFlight = new Map<string, Promise<OlderLoadStatus>>();

export function loadOlderTurns(qc: QueryClient, key: string, untilSeq?: number, opts?: { limit?: number }): Promise<OlderLoadStatus> {
  const busy: Promise<OlderLoadStatus> | undefined = olderInFlight.get(key);
  if (busy) return busy;
  const pageLimit: number = opts?.limit ?? TURNS_PAGE;
  const run = async (): Promise<OlderLoadStatus> => {
    let got = false;
    for (let i = 0; i < 12; i += 1) {
      const cur: TurnsWire | undefined = qc.getQueryData<TurnsWire>(turnsKey(key));
      const before: number | null = olderTurnsBefore(cur);
      if (!cur || before === null || !hasOlder(cur)) break;
      if (untilSeq !== undefined && before <= untilSeq) break;
      const res: TurnsWire = await fetchTurns(key, null, null, { limit: untilSeq !== undefined ? 200 : pageLimit, before, intent: 'user' });
      qc.setQueryData<TurnsWire>(turnsKey(key), (c: TurnsWire | undefined) => (c ? withCursor(mergeTurnsOlder(c, res), cursorOf(c)) : c));
      got = got || res.turns.length > 0;
      if (untilSeq === undefined) break;
    }
    return got ? 'loaded' : 'empty';
  };
  const p: Promise<OlderLoadStatus> = run().catch((): OlderLoadStatus => 'error').finally(() => olderInFlight.delete(key));
  olderInFlight.set(key, p);
  return p;
}

export interface RoomTurnsOptions {
  scope?: RoomScopeKind;
  role?: RoomRoleFilter;
  unreadOnly?: boolean;
}

function resolveRoomSpec(
  projectOrSpec: string | null | RoomQuerySpec = null,
  opts?: RoomTurnsOptions,
): { scope: RoomScopeKind; project: string | null; role: RoomRoleFilter; unreadOnly: boolean } {
  if (projectOrSpec && typeof projectOrSpec === 'object') {
    const project: string | null = projectOrSpec.project ?? null;
    const scope: RoomScopeKind = projectOrSpec.scope ?? (project ? 'lead' : 'butler');
    const role: RoomRoleFilter = scope === 'activity' ? (projectOrSpec.role ?? 'all') : 'all';
    const unreadOnly: boolean = scope === 'activity' ? Boolean(projectOrSpec.unreadOnly) : false;
    return { scope, project: scope === 'lead' ? project : null, role, unreadOnly };
  }
  const project: string | null = typeof projectOrSpec === 'string' && projectOrSpec ? projectOrSpec : null;
  const scope: RoomScopeKind = opts?.scope ?? (project ? 'lead' : 'butler');
  const role: RoomRoleFilter = scope === 'activity' ? (opts?.role ?? 'all') : 'all';
  const unreadOnly: boolean = scope === 'activity' ? Boolean(opts?.unreadOnly) : false;
  return { scope, project: scope === 'lead' ? project : null, role, unreadOnly };
}

function roomIdOf(spec: { scope: RoomScopeKind; project: string | null; role: RoomRoleFilter; unreadOnly: boolean }): string {
  if (spec.scope === 'lead' && spec.project) return `p:${spec.project}`;
  if (spec.scope === 'activity') return `a:${spec.role}:${spec.unreadOnly ? 'u' : 'all'}`;
  return 'b:butler';
}

function roomCacheSlotOf(spec: { scope: RoomScopeKind; project: string | null; role: RoomRoleFilter; unreadOnly: boolean }): string | null {
  if (spec.scope === 'lead' && spec.project) return spec.project;
  if (spec.scope === 'butler') return 'scope:butler';
  if (spec.scope === 'activity' && spec.role === 'all' && !spec.unreadOnly) return 'scope:activity';
  return null;
}

/** 推导纯管家、专项负责人或全部动态房间对账时允许认领的 viewKey 集合，避免同名文字误收其他对话的乐观气泡 */
export function roomViewKeys(
  roomData: Pick<RoomResponse, 'butler_key'>,
  project: string | null,
  snap?: SnapshotResponse,
  extraViewKey?: string | null,
  scope: RoomScopeKind = project ? 'lead' : 'butler',
): string[] {
  const keys = new Set<string>();
  if (extraViewKey) keys.add(extraViewKey);
  if (scope === 'lead' && project) {
    keys.add(`lead:${project}`);
    const proj: SnapshotProject | undefined = snap?.projects.find((p: SnapshotProject) => p.key === project);
    if (proj?.lead_topic_key) keys.add(proj.lead_topic_key);
    for (const t of snap?.topics ?? []) {
      if (t.kind === 'lead' && t.project_key === project) keys.add(t.key);
    }
  } else if (scope === 'activity') {
    keys.add('activity');
    if (roomData.butler_key) keys.add(roomData.butler_key);
    if (snap?.butler_key) keys.add(snap.butler_key);
  } else {
    keys.add('butler');
    if (roomData.butler_key) keys.add(roomData.butler_key);
    if (snap?.butler_key) keys.add(snap.butler_key);
  }
  return [...keys];
}

/** 页面打开后从服务端拉取过房间首屏的标识，首次线上到达时整份替换冷启动 IDB 缓存，避免残留陈旧在跑行 */
const fetchedRooms = new Set<string>();

/** 连续同游标且合并结果无实质变化的次数：用于给活动房等返回重复运行行时的轮询做指数退避，一旦出现任何变化立刻清零恢复全速 */
const roomSameCursorStreak = new Map<string, number>();

function roomBackoffInterval(base: number | false, streak: number): number | false {
  if (base === false || streak <= 0) return base;
  return Math.min(Math.max(base, 1500) * Math.pow(2, Math.min(streak - 1, 2)), 6000);
}

/** 该房间（纯管家、全部动态或专项负责人对话）在本会话中是否已从服务端拉回过真实轮次（区分冷启 IDB 缓存） */
export const isRoomFetched = (projectOrSpec: string | null | RoomQuerySpec = null, opts?: RoomTurnsOptions): boolean =>
  fetchedRooms.has(roomIdOf(resolveRoomSpec(projectOrSpec, opts)));

export { mergeRoomPollResult, resolveRoomPollStrategy };

/** 三路分房轮次（v83）：butler 纯管家 / lead 专项负责人 / activity 全部动态，按 cursor 增量取并按 key 合并 */
export function useRoomTurns(
  enabled = true,
  project: string | null = null,
  viewKey: string | null = null,
  opts?: RoomTurnsOptions,
) {
  const qc: QueryClient = useQueryClient();
  const live: boolean = usePaneActive();
  const tier: PaneTier = usePaneTier();
  const phone: boolean = !useIsDesktop();
  const spec = resolveRoomSpec(project, opts);
  const { scope, project: roomProject, role, unreadOnly } = spec;
  const key: readonly unknown[] = useMemo(
    () => roomKey({ scope, project: roomProject, role, unreadOnly }),
    [scope, roomProject, role, unreadOnly],
  );
  useTrackFocusedQuery(key, enabled && live && tier === 'focused');
  const roomId: string = roomIdOf(spec);
  const cacheSlot: string | null = roomCacheSlotOf(spec);
  const boot = cacheSlot ? {
    initialData: (): RoomWire | undefined => bootRoom(cacheSlot)?.data,
    initialDataUpdatedAt: (): number | undefined => bootRoom(cacheSlot)?.at,
  } : {};
  const roomLimit: number = phone ? ROOM_FIRST_PHONE : ROOM_FIRST;
  return useQuery<RoomWire>({
    queryKey: key,
    queryFn: async (): Promise<RoomWire> => {
      const prev: RoomWire | undefined = qc.getQueryData<RoomWire>(key);
      const seeded: boolean = !!prev && !fetchedRooms.has(roomId);
      // 全部动态只看未读同样走游标增量合并，保留已往上翻出的历史页；原房已读条目由前端 filterActivityRows 实时剔除
      const { after } = resolveRoomPollStrategy(prev, seeded, cursorOf(prev));
      const baseOpts = { scope, project: roomProject, role, unreadOnly };
      const res: RoomWire = await fetchRoom(after, after ? { intent: 'poll', ...baseOpts } : { limit: roomLimit, intent: 'user', ...baseOpts });
      fetchedRooms.add(roomId);
      const cur: RoomWire | undefined = qc.getQueryData<RoomWire>(key) ?? prev;
      const scopeKey: string | null = scope === 'lead' ? viewKey : (res.butler_key ?? cur?.butler_key ?? null);
      if (after && cur && scope !== 'lead' && roomNeedsFullRefetch(cur, res)) {
        const full: RoomWire = await fetchRoom(null, { limit: roomLimit, intent: 'poll', ...baseOpts });
        const latest: RoomWire | undefined = qc.getQueryData<RoomWire>(key) ?? cur;
        const mergedFull: RoomWire = mergeRoomInc(latest, full, { full: true, scopeKey: full.butler_key });
        pendingOps.reconcileRoom(mergedFull, roomViewKeys(mergedFull, roomProject, qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY), viewKey, scope));
        roomSameCursorStreak.delete(roomId);
        if (cacheSlot) rememberRoom(cacheSlot, mergedFull);
        return withCursor(mergedFull, full.cursor ?? res.cursor ?? null);
      }
      const merged: RoomWire = mergeRoomPollResult(cur, res, { seeded, after, scopeKey });
      const nextCursor: string | null = res.cursor ?? after;
      const unchangedSameCursor: boolean = Boolean(
        after
        && nextCursor
        && nextCursor === after
        && cur
        && replaceEqualDeep(cur, merged) === cur,
      );
      if (unchangedSameCursor) {
        roomSameCursorStreak.set(roomId, (roomSameCursorStreak.get(roomId) ?? 0) + 1);
      } else {
        roomSameCursorStreak.delete(roomId);
      }
      pendingOps.reconcileRoom(merged, roomViewKeys(merged, roomProject, qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY), viewKey, scope));
      if (cacheSlot) rememberRoom(cacheSlot, merged);
      return withCursor(merged, res.cursor ?? after);
    },
    structuralSharing: keepCursor,
    enabled: enabled && live,
    ...quietWhenHidden(live),
    refetchInterval: (q): number | false => {
      const streak: number = roomSameCursorStreak.get(roomId) ?? 0;
      if (q.state.data?.turns.some(isRunningTurn)) {
        return roomBackoffInterval(panePollInterval(tier, true, phone, POLL_MS, SLOW_POLL_MS), streak);
      }
      const snap: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
      let busy = false;
      if (scope === 'lead' && roomProject) {
        busy = !!snap?.topics.some((t: SnapshotTopic) => t.project_key === roomProject && (t.kind === 'lead' || t.kind === 'topic') && t.state === '在做');
      } else if (scope === 'butler') {
        // 纯管家页只由管家自身和直管独立话题驱动高频轮询，不受无关专项负责人拖累
        busy = !!snap?.topics.some((t: SnapshotTopic) => (t.kind === 'butler' || (t.kind === 'topic' && !t.project_key && !t.chat)) && t.state === '在做');
      } else {
        // 全部动态只由会流式写入该房间的管家/负责人运行态驱动快轮询，普通子话题交回由快照变更按需失效刷新
        busy = !!snap?.topics.some((t: SnapshotTopic) => (t.kind === 'butler' || t.kind === 'lead') && t.state === '在做');
      }
      return roomBackoffInterval(panePollInterval(tier, busy, phone, POLL_MS, SLOW_POLL_MS), streak);
    },
    staleTime: (q): number => (q.state.data?.turns.some(isRunningTurn) ? 1000 : 15_000),
    gcTime: KEEP_MS,
    ...boot,
  });
}

/** 房间往上翻到顶：取更早的一段（K3）；带 until 时循环往回取到目标轮次（最多 12 页） */
const roomOlder = new Map<string, Promise<OlderLoadStatus>>();

export function loadOlderRoom(
  qc: QueryClient,
  projectOrSpec: string | null | RoomQuerySpec = null,
  until?: { topicKey: string; seq: number },
  opts?: { limit?: number; scope?: RoomScopeKind; role?: RoomRoleFilter; unreadOnly?: boolean },
): Promise<OlderLoadStatus> {
  const spec = resolveRoomSpec(projectOrSpec, opts);
  const { scope, project: roomProject, role, unreadOnly } = spec;
  const id: string = `${roomIdOf(spec)}:${until ? `${until.topicKey}#${until.seq}` : ''}`;
  const inFlight: Promise<OlderLoadStatus> | undefined = roomOlder.get(id);
  if (inFlight) return inFlight;
  const key: readonly unknown[] = roomKey({ scope, project: roomProject, role, unreadOnly });
  const pageLimit: number = opts?.limit ?? ROOM_PAGE;
  const reached = (cur: RoomWire): boolean => {
    if (!until) return true;
    if (cur.turns.some((t: TurnView) => t.topic_key === until.topicKey && t.seq === until.seq)) return true;
    const own: TurnView[] = cur.turns.filter((t: TurnView) => t.topic_key === until.topicKey);
    return own.length > 0 && own.every((t: TurnView) => t.seq <= until.seq);
  };
  const run = async (): Promise<OlderLoadStatus> => {
    let loadedAny = false;
    const steps: number = until ? 12 : 1;
    for (let step = 0; step < steps; step += 1) {
      const cur: RoomWire | undefined = qc.getQueryData<RoomWire>(key);
      if (!cur || !hasOlder(cur)) return loadedAny ? 'loaded' : 'empty';
      if (until && reached(cur)) return 'loaded';
      const before: number | null = olderRoomBefore(cur);
      if (before === null) {
        // 说还有更早的，却找不到起点（轮次都没有时刻）：当没有了，别留一个点不动的按钮
        qc.setQueryData<RoomWire>(key, (c: RoomWire | undefined) => (c ? withCursor({ ...c, has_more: false }, cursorOf(c)) : c));
        return loadedAny ? 'loaded' : 'empty';
      }
      const res: RoomWire = await fetchRoom(null, { limit: pageLimit, before, intent: 'user', scope, project: roomProject, role, unreadOnly });
      qc.setQueryData<RoomWire>(key, (c: RoomWire | undefined) => (c ? withCursor(mergeRoomOlder(c, res), cursorOf(c)) : c));
      if (!res.turns.length) return loadedAny ? 'loaded' : 'empty';
      loadedAny = true;
      if (!until) return 'loaded';
      const after: RoomWire | undefined = qc.getQueryData<RoomWire>(key);
      if (after && reached(after)) return 'loaded';
    }
    return loadedAny ? 'loaded' : 'empty';
  };
  const p: Promise<OlderLoadStatus> = run().catch((): OlderLoadStatus => 'error').finally(() => roomOlder.delete(id));
  roomOlder.set(id, p);
  return p;
}
