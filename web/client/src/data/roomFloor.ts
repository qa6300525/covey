import type { CollabView, RoomResponse, TurnView } from '@shared/api.interface';
import { mergeEvents, mergeSteps } from '../hooks/turnStreamLogic';
import { mergeRunningUsage } from '@shared/usage';

/**
 * 往上翻的下界（floor）：只由首屏和往上翻取到的连续历史段决定，仅存于前端缓存、不进数据契约。
 * 增量（after）重推较早的旧轮次时不动它，避免拉低翻页起点导致中间未加载的历史段被跳过。
 */
export type RoomWithFloor = RoomResponse & {
  floor?: number;
  /** 因满页截断而跳过驱逐的旧 running key，仅存于前端缓存：后续空轮询不再误删，服务端再次返回该 key 时解除 */
  truncatedKeys?: readonly string[];
};

export function turnAt(t: TurnView): number {
  if (t.relayed_at) return t.relayed_at;
  if (t.role === 'owner') return t.started_at ?? t.ended_at ?? 0;
  return t.ended_at || t.started_at || 0;
}

function floorOf(r: RoomWithFloor | undefined): number | undefined {
  const f: unknown = r?.floor;
  return typeof f === 'number' && Number.isFinite(f) ? f : undefined;
}

function minAt(ts: readonly TurnView[]): number | undefined {
  let min = Infinity;
  for (const t of ts) {
    const at: number = turnAt(t);
    if (at > 0 && at < min) min = at;
  }
  return Number.isFinite(min) ? min : undefined;
}

function lower(a: number | undefined, b: number | undefined): number | undefined {
  return a === undefined ? b : b === undefined ? a : Math.min(a, b);
}

function withFloor(
  r: RoomResponse,
  floor: number | undefined,
  truncatedKeys?: readonly string[],
): RoomWithFloor {
  const out: RoomWithFloor = floor === undefined ? { ...r } : { ...r, floor };
  if (truncatedKeys && truncatedKeys.length > 0) out.truncatedKeys = truncatedKeys;
  else delete out.truncatedKeys;
  return out;
}

function mergeCollabs(prev: CollabView[] | undefined, next: CollabView[] | undefined): CollabView[] {
  const byKey = new Map<string, CollabView>((prev ?? []).map((c: CollabView) => [c.key, c]));
  for (const c of next ?? []) byKey.set(c.key, c);
  return [...byKey.values()];
}

// 与服务端 web/server/modules/workbench/workbench.query.service.ts 房间查询各桶上限保持一致
const ROOM_BUTLER_CAP = 160;
const ROOM_LEAD_CAP = 60;
const ROOM_RELAYED_CAP = 80;
const ROOM_PAGE_CAP = 40;

function isRoomBucketTruncated(
  prev: RoomWithFloor,
  res: RoomResponse,
  turn: TurnView,
  topicCounts: ReadonlyMap<string, number>,
  relayedCount: number,
): boolean {
  // 无游标时服务端走 roomPage(limit=40) 分页查询，满页即可能截断
  if (!prev.cursor && res.turns.length >= ROOM_PAGE_CAP) return true;
  if (turn.relayed_at) return relayedCount >= ROOM_RELAYED_CAP;
  const topicKey: string = turn.topic_key ?? '';
  const count: number = topicCounts.get(topicKey) ?? 0;
  if (res.butler_key && topicKey === res.butler_key) return count >= ROOM_BUTLER_CAP;
  return count >= ROOM_LEAD_CAP;
}

/** 仅将 agent 的终态轮次计为完成信号，排除 owner（主人补充）及非终态（running/waiting） */
function isFinishedAgentTurn(t: TurnView): boolean {
  return t.role === 'agent' && t.status !== 'running' && t.status !== 'waiting';
}

const isTerminalStatus = (st: string | undefined): boolean => st === 'done' || st === 'failed' || st === 'stopped';

/** 仅当同 key 的终态旧轮与新 running 轮确属同一条 agent 任务时才防复活；不同角色（如 owner vs agent）或不同任务绝不互挡 */
function isSameTurnForResurrectionGuard(old: TurnView, incoming: TurnView): boolean {
  if (old.role !== incoming.role || old.role !== 'agent') return false;
  if (old.job_id && incoming.job_id) return old.job_id === incoming.job_id;
  if (old.started_at && incoming.started_at) {
    return Math.abs(old.started_at - incoming.started_at) <= 5;
  }
  return false;
}

function isSameRunningTurn(old: TurnView, incoming: TurnView): boolean {
  if (old.role !== incoming.role) return false;
  if (old.job_id && incoming.job_id) return old.job_id === incoming.job_id;
  if (old.started_at && incoming.started_at) {
    return Math.abs(old.started_at - incoming.started_at) <= 60;
  }
  return true;
}

/** 合并同 key 的运行轮：防止同任务终态（含 stopped）复活、防止跨角色/跨任务 seq 偏移吞掉新运行轮、防止 live_seq 更高时丢弃 web-push 完整字段、防止空 body 擦除已有正文 */
function mergeRunningTurnPair(old: TurnView | undefined, incoming: TurnView): TurnView {
  if (!old || old.role !== incoming.role) return incoming;
  if (incoming.status === 'running') {
    if (isTerminalStatus(old.status)) {
      return isSameTurnForResurrectionGuard(old, incoming) ? old : incoming;
    }
    if (old.status === 'running' && isSameRunningTurn(old, incoming)) {
      const usage = mergeRunningUsage(old.usage, incoming.usage);
      const steps = old.steps?.length || incoming.steps?.length ? mergeSteps(old.steps, incoming.steps) : undefined;
      const liveEvents = old.live_events?.length || incoming.live_events?.length ? mergeEvents(old.live_events, incoming.live_events) : undefined;
      const oldIsNewer = (old.live_seq ?? 0) > (incoming.live_seq ?? 0);
      const body = oldIsNewer
        ? (incoming.body.length > old.body.length ? incoming.body : old.body)
        : (incoming.body.length >= old.body.length ? incoming.body : old.body);
      if (oldIsNewer) {
        // old 拥有更高 live_seq（来自 SSE）：保留 old 较新的实时阶段/心跳/正文，同时吸收 incoming 的完整 steps/live_events/usage/context/plan/images/stopping
        return {
          ...incoming,
          ...old,
          body,
          ...(usage ? { usage } : {}),
          ...(steps ? { steps } : {}),
          ...(liveEvents ? { live_events: liveEvents } : {}),
          ...(incoming.context && !old.context ? { context: incoming.context } : {}),
          ...(incoming.plan && !old.plan ? { plan: incoming.plan } : {}),
          ...(incoming.images?.length && !old.images?.length ? { images: incoming.images } : {}),
          ...(incoming.artifacts?.length && !old.artifacts?.length ? { artifacts: incoming.artifacts } : {}),
          ...(incoming.stopping !== undefined && old.stopping === undefined ? { stopping: incoming.stopping } : {}),
        };
      }
      return {
        ...incoming,
        body,
        ...(usage ? { usage } : {}),
        ...(steps ? { steps } : {}),
        ...(liveEvents ? { live_events: liveEvents } : {}),
      };
    }
  }
  return incoming;
}

/** 识别同话题因 seq 整体前移导致的旧副本（同一 job_id 已迁至新 key，或同一 owner 轮在确认发生重排后已下移至更小 seq） */
function buildRelocatedMaps(prevTurns: readonly TurnView[], nextTurns: readonly TurnView[]) {
  const prevByKey = new Map<string, TurnView>(prevTurns.map((t: TurnView) => [t.key, t]));
  const agentJobKey = new Map<string, string>();
  const shiftedTopics = new Set<string>();
  const shiftedOwnersByTopic = new Map<string, TurnView[]>();
  for (const r of nextTurns) {
    const tk: string = r.topic_key ?? '';
    if (r.role === 'agent' && r.job_id) {
      agentJobKey.set(`${tk}\0${r.job_id}`, r.key);
    }
    const old: TurnView | undefined = prevByKey.get(r.key);
    if (old && (old.role !== r.role || (old.job_id && r.job_id && old.job_id !== r.job_id))) {
      shiftedTopics.add(tk);
    }
    if (r.role === 'owner' && (r.started_at ?? 0) > 0) {
      const list = shiftedOwnersByTopic.get(tk);
      if (list) list.push(r);
      else shiftedOwnersByTopic.set(tk, [r]);
    }
  }
  return { agentJobKey, shiftedTopics, shiftedOwnersByTopic };
}

function isRelocatedStaleTurn(
  t: TurnView,
  nextKeys: ReadonlySet<string>,
  maps: ReturnType<typeof buildRelocatedMaps>,
): boolean {
  if (nextKeys.has(t.key)) return false;
  const tk: string = t.topic_key ?? '';
  if (t.role === 'agent' && t.job_id) {
    const movedKey = maps.agentJobKey.get(`${tk}\0${t.job_id}`);
    if (movedKey && movedKey !== t.key) return true;
  }
  if (t.role === 'owner' && maps.shiftedTopics.has(tk) && (t.started_at ?? 0) > 0) {
    const owners = maps.shiftedOwnersByTopic.get(tk);
    if (owners?.some((r: TurnView) => r.seq < t.seq && r.started_at === t.started_at && r.body.trim() === t.body.trim())) {
      return true;
    }
  }
  return false;
}

function isRoomPinnedTurn(t: TurnView): boolean {
  return t.status === 'running' || t.status === 'waiting';
}

function regularMinAt(ts: readonly TurnView[]): number | undefined {
  let min = Infinity;
  for (const t of ts) {
    if (isRoomPinnedTurn(t)) continue;
    const at: number = turnAt(t);
    if (at > 0 && at < min) min = at;
  }
  return Number.isFinite(min) ? min : undefined;
}

/**
 * 手里那份和刚取到的最近一页之间缺了一段：这一页前面还有更早的（has_more），手里最新的常规轮次却比这一页的起点（pageFloor）还早。
 * 两份直接并在一起，中间那段既不画，往上翻也取不到（下界沿用手里那份的）。
 */
export function roomPageGap(
  prevTurns: readonly TurnView[],
  res: RoomResponse,
  pageFloor: number | undefined,
): boolean {
  if (res.has_more !== true || pageFloor === undefined) return false;
  return !prevTurns.some((t: TurnView) => !isRoomPinnedTurn(t) && turnAt(t) >= pageFloor);
}

/**
 * 增量被服务端截断（truncated=true）时，中间会不会缺一段、要不要另取最近一页补：
 * 每一路都从最新的往回取，超过上限才截断，被截掉的只会比带回来的更早。
 * 带回来的常规轮次手里都有（或比往上翻的下界还早，翻得到），就没缺；60s 游标重叠期间不会每次多取一页。
 */
export function roomNeedsCatchUp(prev: RoomWithFloor | undefined, inc: RoomResponse): boolean {
  if (!prev || !inc.truncated) return false;
  const held = new Set<string>(prev.turns.map((t: TurnView) => t.key));
  const floor: number = floorOf(prev) ?? regularMinAt(prev.turns) ?? minAt(prev.turns) ?? 0;
  return inc.turns.some((t: TurnView) => !isRoomPinnedTurn(t) && !held.has(t.key) && turnAt(t) >= floor);
}

function stripTransientRoomFlags(res: RoomResponse): RoomResponse {
  if (!('truncated' in res)) return res;
  const { truncated: _truncated, ...rest } = res;
  return rest;
}

export interface MergeRoomOptions {
  /** 整页刷新（无 after 游标或截断补拉后的最新一页）：若与手里旧数据接不上（存在中间断层），整份替换为新页 */
  full?: boolean;
}

/** 首次拉取或增量（after）合并：首次记下首屏下界，增量沿用旧下界不被重推的更早旧行拉低；
 *  服务端 /api/room 增量查询在未触及对应桶上限时始终带回仍在库中的 status='running' 及更新过的轮次，
 *  未截断且未出现在本次响应中的旧 running 行已被服务端按 last_seq 清理（如负责人静默唤醒被停止/结束），必须移除；
 *  若响应携带 topic_max_seq（或检出同任务/重排迁移），同步清理因 seq 整体前移已被服务端删除的尾部旧行，防止双气泡残留；
 *  触及桶上限被截断时不误删仍在库中的历史记录；整页刷新与旧数据接不上时整份替换防中间永久缺段。 */
export function mergeRoomResponse(
  prev: RoomWithFloor | undefined,
  res: RoomResponse,
  opts: MergeRoomOptions = {},
): RoomWithFloor {
  const cleanRes: RoomResponse = stripTransientRoomFlags(res);
  const pageFloor: number | undefined = regularMinAt(cleanRes.turns) ?? minAt(cleanRes.turns);
  if (!prev || prev.butler_key !== cleanRes.butler_key) return withFloor(cleanRes, pageFloor);
  const nextKeys = new Set<string>();
  const topicCounts = new Map<string, number>();
  const maxFinishedAgentSeqByTopic = new Map<string, number>();
  const noteFinishedAgent = (t: TurnView): void => {
    if (!isFinishedAgentTurn(t)) return;
    const topicKey: string = t.topic_key ?? '';
    if (t.seq > (maxFinishedAgentSeqByTopic.get(topicKey) ?? 0)) maxFinishedAgentSeqByTopic.set(topicKey, t.seq);
  };
  let relayedCount = 0;
  for (const t of prev.turns) noteFinishedAgent(t);
  for (const t of cleanRes.turns) {
    nextKeys.add(t.key);
    noteFinishedAgent(t);
    if (t.relayed_at) {
      relayedCount += 1;
    } else {
      const topicKey: string = t.topic_key ?? '';
      topicCounts.set(topicKey, (topicCounts.get(topicKey) ?? 0) + 1);
    }
  }
  const relocated = buildRelocatedMaps(prev.turns, cleanRes.turns);
  const topicMaxSeq = cleanRes.topic_max_seq;
  const protectedKeys = new Set<string>(prev.truncatedKeys ?? []);
  for (const key of nextKeys) protectedKeys.delete(key);
  const byKey = new Map<string, TurnView>();
  for (const t of prev.turns) {
    const tk: string = t.topic_key ?? '';
    const serverMaxSeq = topicMaxSeq && tk in topicMaxSeq ? topicMaxSeq[tk] : undefined;
    if (typeof serverMaxSeq === 'number' && Number.isFinite(serverMaxSeq) && t.seq > serverMaxSeq && !nextKeys.has(t.key)) {
      protectedKeys.delete(t.key);
      continue;
    }
    if (isRelocatedStaleTurn(t, nextKeys, relocated)) {
      protectedKeys.delete(t.key);
      continue;
    }
    if (t.status === 'running' && !nextKeys.has(t.key)) {
      const keepProtected: boolean = protectedKeys.has(t.key);
      const truncatedNow: boolean = !keepProtected && (res.truncated === true || isRoomBucketTruncated(prev, res, t, topicCounts, relayedCount));
      if (keepProtected || truncatedNow) {
        const topicKey: string = t.topic_key ?? '';
        const superseded: boolean = t.role === 'agent' && (maxFinishedAgentSeqByTopic.get(topicKey) ?? 0) > t.seq;
        if (superseded) {
          protectedKeys.delete(t.key);
          // 同话题已有更大 seq 的 agent 终态轮次：空占位（无正文无步骤）直接清除；有正文的历史行保留内容但结算为 done
          if (!t.body.trim() && !(t.steps?.length)) continue;
          byKey.set(t.key, { ...t, status: 'done' });
          continue;
        }
        if (truncatedNow) protectedKeys.add(t.key);
        byKey.set(t.key, t);
        continue;
      }
      continue;
    }
    byKey.set(t.key, t);
  }
  if (opts.full && roomPageGap([...byKey.values()], cleanRes, pageFloor)) {
    return withFloor(cleanRes, pageFloor);
  }
  for (const t of cleanRes.turns) byKey.set(t.key, mergeRunningTurnPair(byKey.get(t.key), t));
  for (const key of protectedKeys) {
    if (!byKey.has(key)) protectedKeys.delete(key);
  }
  const turns: TurnView[] = [...byKey.values()];
  const collabs = prev.collabs || cleanRes.collabs ? mergeCollabs(prev.collabs, cleanRes.collabs) : undefined;
  const { has_more: _hm, ...rest } = {
    ...cleanRes,
    turns,
    cursor: cleanRes.cursor ?? prev.cursor,
    ...(collabs?.length ? { collabs } : {}),
  };
  const floor: number | undefined = turns.length ? (floorOf(prev) ?? minAt(turns) ?? pageFloor) : undefined;
  const merged: RoomResponse = prev.has_more === undefined ? rest : { ...rest, has_more: prev.has_more };
  return withFloor(merged, floor, protectedKeys.size > 0 ? [...protectedKeys] : undefined);
}

/**
 * 增量被截断、中间可能缺一段（roomNeedsCatchUp）时，用随后另取的最近一页 page 补齐：
 * - 先判断 page 与手里原来那份 prev 是否接得上：接不上只留最近一页（整份换掉清断层）；
 * - 接得上则先并增量 inc、再并更新的最近一页 page，避免 inc 的旧水位/旧发件盖掉这中间新到的轮次。
 */
export function mergeRoomCatchUp(
  prev: RoomWithFloor,
  inc: RoomResponse,
  page: RoomResponse,
): RoomWithFloor {
  const cleanPage: RoomResponse = stripTransientRoomFlags(page);
  const pageFloor: number | undefined = regularMinAt(cleanPage.turns) ?? minAt(cleanPage.turns);
  const topicMaxSeq = inc.topic_max_seq ?? cleanPage.topic_max_seq;
  const trimmedPrev: TurnView[] = topicMaxSeq
    ? prev.turns.filter((t: TurnView) => {
        const tk: string = t.topic_key ?? '';
        const serverMax = tk in topicMaxSeq ? topicMaxSeq[tk] : undefined;
        return typeof serverMax !== 'number' || !Number.isFinite(serverMax) || t.seq <= serverMax;
      })
    : prev.turns;
  if (roomPageGap(trimmedPrev, cleanPage, pageFloor)) {
    return mergeRoomResponse(prev, cleanPage, { full: true });
  }
  const afterInc: RoomWithFloor = mergeRoomResponse(prev, inc);
  return mergeRoomResponse(afterInc, cleanPage, { full: true });
}

const TURNS_INCREMENTAL_LIMIT = 500;

/** 话题页 /api/topics/:key/turns 增量合并：服务端增量查询带 (seq > after or status = 'running' or _updated_at > since)，
 *  话题仍在执行时，增量暂缺运行中 agent 回答（含末尾存在 queued 排队补充消息的场景）不代表它已被删除；
 *  若服务端返回 maxSeq 或检测到 seq 整体前移，及时清理已删旧尾部行防重复气泡。 */
export function mergeTopicTurns(
  prevTurns: readonly TurnView[], nextTurns: readonly TurnView[], after: number,
  atRequest: readonly TurnView[] = prevTurns,
  running = false,
  opts?: { truncated?: boolean; maxSeq?: number },
): TurnView[] {
  const nextKeys = new Set<string>(nextTurns.map((t: TurnView) => t.key));
  const complete: boolean = opts?.truncated === true ? false : nextTurns.length < TURNS_INCREMENTAL_LIMIT;
  const relocated = buildRelocatedMaps(prevTurns, nextTurns);
  const serverMaxSeq = typeof opts?.maxSeq === 'number' && Number.isFinite(opts.maxSeq) ? opts.maxSeq : undefined;
  const byKey = new Map<string, TurnView>();
  for (const t of prevTurns) {
    if (isRelocatedStaleTurn(t, nextKeys, relocated)) continue;
    const arrivedDuringFetch = atRequest !== prevTurns && !atRequest.includes(t);
    const supersededByAgent = nextTurns.some(
      (row) => row.role === 'agent' && (
        (t.job_id && row.job_id === t.job_id && isTerminalStatus(row.status))
        || (row.seq > t.seq && isTerminalStatus(row.status))
      ),
    );
    const recentStreamTurn = t.status === 'running' && arrivedDuringFetch && !supersededByAgent;
    if (serverMaxSeq !== undefined && t.seq > serverMaxSeq && !nextKeys.has(t.key)) {
      if (!recentStreamTurn) continue;
    }
    if (complete && !nextKeys.has(t.key) && (t.status === 'running' || t.seq > after)) {
      // 保护任意仍在运行的 agent 轮次：即使末尾已有 owner(queued) 排队补充消息，也不得误删运行轮
      const activeRunningAgent = running && t.role === 'agent' && t.status === 'running' && !supersededByAgent;
      if (!(activeRunningAgent || recentStreamTurn)) continue;
    }
    byKey.set(t.key, t);
  }
  for (const t of nextTurns) {
    byKey.set(t.key, mergeRunningTurnPair(byKey.get(t.key), t));
  }
  return [...byKey.values()].sort((a: TurnView, b: TurnView) => a.seq - b.seq);
}

/** 往上翻的起点：优先取已记录的连续下界 floor，没有（旧缓存）再退回已有行最小时间 */
export function olderRoomBefore(prev: RoomWithFloor | undefined): number | null {
  if (!prev || !prev.turns.length) return null;
  const f: number | undefined = floorOf(prev) ?? minAt(prev.turns);
  return f ?? null;
}

/** 合并往上翻取到的更早一段：更新连续下界 floor 为更早值，已有较新版本按 key 覆盖旧段 */
export function mergeOlderRoom(prev: RoomWithFloor | undefined, res: RoomResponse): RoomWithFloor | undefined {
  if (!prev) return prev;
  const byKey = new Map<string, TurnView>(res.turns.map((t: TurnView) => [t.key, t]));
  for (const t of prev.turns) byKey.set(t.key, t);
  const prevFloor: number | undefined = floorOf(prev) ?? minAt(prev.turns);
  const floor: number | undefined = lower(prevFloor, minAt(res.turns));
  return withFloor(
    { ...prev, turns: [...byKey.values()], has_more: res.has_more === true && res.turns.length > 0 },
    floor,
    prev.truncatedKeys,
  );
}
