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

/** 合并同 key 的运行轮：防止终态（含 stopped）复活、防止 live_seq 更高时丢弃 web-push 完整字段、防止空 body 擦除已有正文 */
function mergeRunningTurnPair(old: TurnView | undefined, incoming: TurnView): TurnView {
  if (!old) return incoming;
  const sameJob = !old.job_id || !incoming.job_id || old.job_id === incoming.job_id;
  if (incoming.status === 'running' && sameJob) {
    if (isTerminalStatus(old.status)) return old;
    if (old.status === 'running') {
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

/** 首次拉取或增量（after）合并：首次记下首屏下界，增量沿用旧下界不被重推的更早旧行拉低；
 *  服务端 /api/room 增量查询在未触及对应桶上限时始终带回仍在库中的 status='running' 及更新过的轮次，
 *  未截断且未出现在本次响应中的旧 running 行已被服务端按 last_seq 清理（如负责人静默唤醒被停止/结束），必须移除；
 *  触及桶上限被截断时不误删仍在库中的历史记录。 */
export function mergeRoomResponse(prev: RoomWithFloor | undefined, res: RoomResponse): RoomWithFloor {
  if (!prev || prev.butler_key !== res.butler_key) return withFloor(res, minAt(res.turns));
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
  for (const t of res.turns) {
    nextKeys.add(t.key);
    noteFinishedAgent(t);
    if (t.relayed_at) {
      relayedCount += 1;
    } else {
      const topicKey: string = t.topic_key ?? '';
      topicCounts.set(topicKey, (topicCounts.get(topicKey) ?? 0) + 1);
    }
  }
  const protectedKeys = new Set<string>(prev.truncatedKeys ?? []);
  for (const key of nextKeys) protectedKeys.delete(key);
  const byKey = new Map<string, TurnView>();
  for (const t of prev.turns) {
    if (t.status === 'running' && !nextKeys.has(t.key)) {
      const keepProtected: boolean = protectedKeys.has(t.key);
      const truncatedNow: boolean = !keepProtected && isRoomBucketTruncated(prev, res, t, topicCounts, relayedCount);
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
  for (const t of res.turns) byKey.set(t.key, mergeRunningTurnPair(byKey.get(t.key), t));
  for (const key of protectedKeys) {
    if (!byKey.has(key)) protectedKeys.delete(key);
  }
  const turns: TurnView[] = [...byKey.values()];
  const collabs = prev.collabs || res.collabs ? mergeCollabs(prev.collabs, res.collabs) : undefined;
  const { has_more: _hm, ...rest } = {
    ...res,
    turns,
    cursor: res.cursor ?? prev.cursor,
    ...(collabs?.length ? { collabs } : {}),
  };
  const floor: number | undefined = turns.length ? (floorOf(prev) ?? minAt(turns) ?? minAt(res.turns)) : undefined;
  const merged: RoomResponse = prev.has_more === undefined ? rest : { ...rest, has_more: prev.has_more };
  return withFloor(merged, floor, protectedKeys.size > 0 ? [...protectedKeys] : undefined);
}

const TURNS_INCREMENTAL_LIMIT = 500;

/** 话题页 /api/topics/:key/turns 增量合并：服务端增量查询带 (seq > after or status = 'running' or _updated_at > since)，
 *  话题仍在执行时，增量暂缺运行中 agent 回答（含末尾存在 queued 排队补充消息的场景）不代表它已被删除。 */
export function mergeTopicTurns(
  prevTurns: readonly TurnView[], nextTurns: readonly TurnView[], after: number,
  atRequest: readonly TurnView[] = prevTurns,
  running = false,
  opts?: { truncated?: boolean },
): TurnView[] {
  const nextKeys = new Set<string>(nextTurns.map((t: TurnView) => t.key));
  const complete: boolean = opts?.truncated === true ? false : nextTurns.length < TURNS_INCREMENTAL_LIMIT;
  const byKey = new Map<string, TurnView>();
  for (const t of prevTurns) {
    if (complete && !nextKeys.has(t.key) && (t.status === 'running' || t.seq > after)) {
      const arrivedDuringFetch = atRequest !== prevTurns && !atRequest.includes(t);
      const supersededByAgent = nextTurns.some(
        (row) => row.role === 'agent' && (
          (t.job_id && row.job_id === t.job_id && isTerminalStatus(row.status))
          || (row.seq > t.seq && isTerminalStatus(row.status))
        ),
      );
      // 保护任意仍在运行的 agent 轮次：即使末尾已有 owner(queued) 排队补充消息，也不得误删运行轮
      const activeRunningAgent = running && t.role === 'agent' && t.status === 'running' && !supersededByAgent;
      const recentStreamTurn = t.status === 'running' && arrivedDuringFetch && !supersededByAgent;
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
