import type { CollabView, RoomResponse, TurnView } from '@shared/api.interface';

/**
 * 往上翻的下界（floor）：只由首屏和往上翻取到的连续历史段决定，仅存于前端缓存、不进数据契约。
 * 增量（after）重推较早的旧轮次时不动它，避免拉低翻页起点导致中间未加载的历史段被跳过。
 */
export type RoomWithFloor = RoomResponse & { floor?: number };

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

function withFloor(r: RoomResponse, floor: number | undefined): RoomWithFloor {
  return floor === undefined ? r : { ...r, floor };
}

function mergeCollabs(prev: CollabView[] | undefined, next: CollabView[] | undefined): CollabView[] {
  const byKey = new Map<string, CollabView>((prev ?? []).map((c: CollabView) => [c.key, c]));
  for (const c of next ?? []) byKey.set(c.key, c);
  return [...byKey.values()];
}

/** 首次拉取或增量（after）合并：首次记下首屏下界，增量沿用旧下界不被重推的更早旧行拉低 */
export function mergeRoomResponse(prev: RoomWithFloor | undefined, res: RoomResponse): RoomWithFloor {
  if (!prev || prev.butler_key !== res.butler_key) return withFloor(res, minAt(res.turns));
  const byKey = new Map<string, TurnView>(prev.turns.map((t: TurnView) => [t.key, t]));
  for (const t of res.turns) byKey.set(t.key, t);
  const collabs = prev.collabs || res.collabs ? mergeCollabs(prev.collabs, res.collabs) : undefined;
  const { has_more: _hm, ...rest } = {
    ...res,
    turns: [...byKey.values()],
    cursor: res.cursor ?? prev.cursor,
    ...(collabs?.length ? { collabs } : {}),
  };
  const floor: number | undefined = floorOf(prev) ?? minAt(prev.turns) ?? minAt(res.turns);
  const merged: RoomResponse = prev.has_more === undefined ? rest : { ...rest, has_more: prev.has_more };
  return withFloor(merged, floor);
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
  );
}
