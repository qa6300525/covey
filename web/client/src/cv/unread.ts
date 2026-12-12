import type { QueryClient } from '@tanstack/react-query';
import { ROOM_KEY_RE, type RoomReadMark, type RoomReadRequest, type RoomReadUpsertItem, type RoomScopeKind, type SnapshotResponse } from '@shared/api.interface';
import { SNAPSHOT_KEY } from '@client/src/hooks/query-shared';
import { browserStore } from '@client/src/lib/browserStore';

/**
 * 跨端分房已读水位引擎（v83）：
 * - 覆盖纯管家（butler）、专项负责人（lead:<project>）与全部动态（activity）；
 * - 服务端 snapshot.room_reads[roomKey] / GET /api/room.room_read 为跨端主源，localStorage['covey.room.read.v2'] 作冷启缓存与离线兜底；
 * - 水位严格单调前进（max(local.at, server.at)），切底阅读 1.5s 防抖调 PUT /api/room/read，切后台/关页走 keepalive 立即上报；
 * - 全部动态中已在原房（home_room）读过的消息视觉退让且不计入未读红点与分界线。
 */

export type ReadMark = RoomReadMark;

/** 时间线上的一条里这里用到的字段 */
export interface UnreadRow {
  key: string;
  role: string;
  synth?: string;
  room_at: number;
  home_room?: string;
  topic_key?: string;
  turn_project_key?: string;
}

export interface Unread {
  /** 第一条未读在 rows 里的下标；没有未读是 -1 */
  first: number;
  /** 未读几条（只数别人说的） */
  n: number;
}

/** 将 topic:<tid> / 无 home_room 旧行 / synth='question' 映射回所属原房（与服务端 effectiveHomeRoomSql 同口径） */
export interface HomeReadContext {
  butlerKey?: string | null;
  topicProject?: ReadonlyMap<string, string> | null;
  projects?: readonly { key: string; lead_topic_key?: string | null }[];
  topics?: readonly { key: string; project_key?: string | null }[];
}

export interface UnreadOptions {
  /** 各房间的最新已读水位（用于全部动态扣除已在原房读过的条目） */
  homeReads?: Readonly<Record<string, ReadMark>> | null;
  /** 当前所在房间键（仅在 activity 视图中启用原房已读扣除） */
  currentRoomKey?: string | null;
  /** 原房归属解析上下文（把 topic:* 与旧行对齐到 butler / lead:<pid>） */
  homeCtx?: HomeReadContext | null;
}

/** 构造合法的分房水位键；无效时返回 null */
export function roomReadKeyOf(scope: RoomScopeKind, project?: string | null): string | null {
  const key: string = scope === 'lead' ? (project ? `lead:${project}` : '') : scope;
  return ROOM_KEY_RE.test(key) ? key : null;
}

/** 数不数：管家、负责人和话题的回答，等你回答的问题。你自己说的、事件行、协作往返和回执、专项进出不数 */
export const counts = (r: UnreadRow): boolean => {
  if (r.synth) return r.synth === 'question';
  return r.role !== 'owner' && r.role !== 'event';
};

/** 解析一条消息在全部动态里的有效原房键（对齐服务端 effectiveHomeRoomSql：butler | lead:<pid>） */
export function resolveEffectiveHomeRoom(
  row: Pick<UnreadRow, 'home_room' | 'topic_key' | 'turn_project_key'>,
  ctx?: HomeReadContext | null,
): string | null {
  const raw: string = row.home_room ?? '';
  if (raw === 'butler') return 'butler';
  if (raw.startsWith('lead:')) return raw;
  const projectOfTopic = (): string => {
    if (typeof row.turn_project_key === 'string') return row.turn_project_key;
    const tk: string = row.topic_key ?? '';
    if (!tk) return '';
    const mapped: string | undefined = ctx?.topicProject?.get(tk);
    if (mapped) return mapped;
    const hitTopic = ctx?.topics?.find((t) => t.key === tk);
    if (hitTopic?.project_key) return hitTopic.project_key;
    const hitLead = ctx?.projects?.find((p) => p.lead_topic_key === tk);
    return hitLead?.key ?? '';
  };
  if (raw.startsWith('topic:')) {
    const pk: string = projectOfTopic();
    return pk ? `lead:${pk}` : 'butler';
  }
  const tk: string = row.topic_key ?? '';
  if (!tk) return null;
  if (ctx?.butlerKey && tk === ctx.butlerKey) return 'butler';
  const pk: string = projectOfTopic();
  return pk ? `lead:${pk}` : 'butler';
}

/** 全部动态中，该条是否已在原所属房间（butler 或 lead:<project>）被读过 */
export function isHomeRead(
  row: Pick<UnreadRow, 'home_room' | 'room_at' | 'topic_key' | 'turn_project_key'>,
  homeReads: Readonly<Record<string, ReadMark>> | null | undefined,
  currentRoomKey?: string | null,
  ctx?: HomeReadContext | null,
): boolean {
  if (!homeReads || !row.room_at) return false;
  const effHome: string | null = resolveEffectiveHomeRoom(row, ctx);
  if (!effHome) return false;
  if (currentRoomKey && effHome === currentRoomKey) return false;
  const mark: ReadMark | undefined = homeReads[effHome];
  return !!mark && Number.isFinite(mark.at) && row.room_at <= mark.at;
}

/** 已读位置在 rows 里是第几条（这一条及之前都读过）；同秒多条并入已读与服务端 room_at > read_at 对齐，-1 是整个窗口都比它新 */
export function boundary(rows: readonly UnreadRow[], mark: ReadMark): number {
  let last = -1;
  if (mark.key) {
    const at: number = rows.findIndex((r: UnreadRow) => r.key === mark.key);
    if (at >= 0) last = at;
  }
  for (let i: number = last + 1; i < rows.length; i += 1) {
    if (rows[i].room_at <= mark.at) last = i;
  }
  return last;
}

/** 没有已读位置当全读过（第一次来）；有就数它之后别人说的（全部动态自动跳过原房已读项） */
export function unreadOf(rows: readonly UnreadRow[], mark: ReadMark | null, opts?: UnreadOptions): Unread {
  if (!mark) return { first: -1, n: 0 };
  const deductHome: boolean = Boolean(opts?.homeReads && opts.currentRoomKey === 'activity');
  let first = -1;
  let n = 0;
  for (let i: number = boundary(rows, mark) + 1; i < rows.length; i += 1) {
    const row: UnreadRow = rows[i];
    if (!counts(row)) continue;
    if (deductHome && isHomeRead(row, opts?.homeReads, opts?.currentRoomKey, opts?.homeCtx)) continue;
    if (first < 0) first = i;
    n += 1;
  }
  return { first, n };
}

/** 读到最新：时间线上最后一条（不论谁说的）。空的是 null */
export const latestMark = (rows: readonly UnreadRow[]): ReadMark | null => {
  const r: UnreadRow | undefined = rows[rows.length - 1];
  return r ? { key: r.key, at: r.room_at } : null;
};

/** 两个已读位置是不是同一处 */
export const sameMark = (a: ReadMark | null | undefined, b: ReadMark | null | undefined): boolean => {
  const na: ReadMark | null = a ?? null;
  const nb: ReadMark | null = b ?? null;
  return na === null || nb === null ? na === nb : na.key === nb.key && na.at === nb.at;
};

/** 已读位置往前推才算数：新的比旧的早时不退回去；同秒且已有非空 key 时保留原 key（与服务端单调 UPSERT 对齐，避免来回翻转） */
export const advance = (cur: ReadMark | null | undefined, next: ReadMark | null | undefined): ReadMark | null => {
  const a: ReadMark | null = cur ?? null;
  const b: ReadMark | null = next ?? null;
  if (!b) return a;
  if (!a) return b;
  if (b.at > a.at) return b;
  if (b.at === a.at && b.key && !a.key) return b;
  return a;
};

/** 合并本地与服务端跨端水位：按最大时间戳单调收敛，同秒优先保留非空 turn_key（再优先服务端） */
export function mergeReadMark(
  local: ReadMark | null | undefined,
  server: ReadMark | null | undefined,
): ReadMark | null {
  const a: ReadMark | null = local ?? null;
  const b: ReadMark | null = server ?? null;
  if (!a) return b;
  if (!b) return a;
  if (b.at > a.at) return b;
  if (a.at > b.at) return a;
  if (b.key && !a.key) return b;
  if (a.key && !b.key) return a;
  return b;
}

/** 分界线画在哪一条前面：从上次的已读位置起算的第一条未读；它是时间线的第一条（前面没有任何东西）时不画 */
export const lineBefore = (rows: readonly UnreadRow[], anchor: ReadMark | null, opts?: UnreadOptions): number => {
  const u: Unread = unreadOf(rows, anchor, opts);
  return u.first > 0 ? u.first : -1;
};

/** 浮动按钮：none 不画；unread “↓ N 条未读”；latest 回到最新 */
export type Stage = 'none' | 'unread' | 'latest';

/**
 * @param away 不在底部（没在跟随、下面还有东西），照 scrollFollow.showLatest
 * @param n 已读位置之后别人说的有几条
 * @param lineBelow 分界线（第一条未读）还在可视区下面
 */
export function stageOf(away: boolean, n: number, lineBelow: boolean): Stage {
  if (!away) return 'none';
  return n > 0 && lineBelow ? 'unread' : 'latest';
}

/** 按钮上的字：99 条以上写 99+ */
export const unreadWords = (n: number): string => `${n > 99 ? '99+' : n} 条未读`;

/* -- 本地冷启缓存（v2 按房间键存储，兼容旧单键迁移读取） --------------------------------------------- */

const READ_PREF_LEGACY = 'covey.room.read';
export const READ_STORE_V2 = 'covey.room.read.v2';

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

function parseMark(raw: unknown): ReadMark | null {
  if (!raw || typeof raw !== 'object') return null;
  const v = raw as { key?: unknown; at?: unknown };
  const key: string = typeof v.key === 'string' ? v.key : '';
  return typeof v.at === 'number' && Number.isFinite(v.at) && v.at >= 0 ? { key, at: v.at } : null;
}

function parseJsonMark(raw: string | null | undefined): ReadMark | null {
  if (!raw) return null;
  try {
    const parsed: ReadMark | null = parseMark(JSON.parse(raw));
    return parsed && parsed.key ? parsed : null;
  } catch {
    return null;
  }
}

export function loadAllRoomMarks(store: Store | null = browserStore()): Record<string, ReadMark> {
  const out: Record<string, ReadMark> = {};
  if (!store) return out;
  try {
    const raw: string | null = store.getItem(READ_STORE_V2);
    if (!raw) return out;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return out;
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (!ROOM_KEY_RE.test(k)) continue;
      const m: ReadMark | null = parseMark(v);
      if (m) out[k] = m;
    }
  } catch {
    /* 损坏的本地存储按空处理 */
  }
  return out;
}

/** 读取指定房间的本地已读水位；butler / activity 无 v2 记录时兼容读取老版单键 */
export function loadRoomMark(roomKey: string, store: Store | null = browserStore()): ReadMark | null {
  if (!ROOM_KEY_RE.test(roomKey)) return null;
  const map: Record<string, ReadMark> = loadAllRoomMarks(store);
  if (map[roomKey]) return map[roomKey];
  if (roomKey === 'butler' || roomKey === 'activity') {
    try {
      return parseJsonMark(store?.getItem(READ_PREF_LEGACY));
    } catch {
      return null;
    }
  }
  return null;
}

/** 单调写入指定房间的本地已读水位（不会把高水位覆盖成旧水位） */
export function saveRoomMark(roomKey: string, mark: ReadMark, store: Store | null = browserStore()): void {
  if (!store || !ROOM_KEY_RE.test(roomKey)) return;
  try {
    const map: Record<string, ReadMark> = loadAllRoomMarks(store);
    const merged: ReadMark | null = mergeReadMark(map[roomKey], mark);
    if (!merged) return;
    map[roomKey] = merged;
    store.setItem(READ_STORE_V2, JSON.stringify(map));
    if (roomKey === 'butler' && merged.key) {
      store.setItem(READ_PREF_LEGACY, JSON.stringify(merged));
    }
  } catch {
    /* 隐私模式或配额受限时退回内存 */
  }
}

/** 向后兼容旧版单键读取（旧键存在但内容损坏时返回 null，不静默透穿 v2 掩盖坏数据） */
export function loadMark(store: Store | null = browserStore()): ReadMark | null {
  if (!store) return null;
  try {
    const raw: string | null = store.getItem(READ_PREF_LEGACY);
    if (raw !== null) return parseJsonMark(raw);
    return loadRoomMark('butler', store);
  } catch {
    return null;
  }
}

/** 向后兼容旧版单键写入 */
export function saveMark(mark: ReadMark, store: Store | null = browserStore()): void {
  try {
    store?.setItem(READ_PREF_LEGACY, JSON.stringify(mark));
  } catch {
    /* 存不下就只在这一页里记 */
  }
  saveRoomMark('butler', mark, store);
}

/** 计算当前服务端快照与已知轮次中的最大秒级时间戳（不取本机 Date.now()，避免快钟或同步滞后吞掉尚未上屏的新动态） */
export function maxSnapRoomAt(
  snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'room_reads' | 'questions'> | undefined,
  extraTurnMaxAt = 0,
): number {
  let maxAt: number = Number.isFinite(extraTurnMaxAt) && extraTurnMaxAt > 0 ? extraTurnMaxAt : 0;
  for (const t of snap?.topics ?? []) {
    if (typeof t.updated_at === 'number' && Number.isFinite(t.updated_at) && t.updated_at > maxAt) maxAt = t.updated_at;
  }
  for (const p of snap?.projects ?? []) {
    if (typeof p.updated_at === 'number' && Number.isFinite(p.updated_at) && p.updated_at > maxAt) maxAt = p.updated_at;
    if (typeof p.started_at === 'number' && Number.isFinite(p.started_at) && p.started_at > maxAt) maxAt = p.started_at;
  }
  for (const q of snap?.questions ?? []) {
    if (typeof q.asked_at === 'number' && Number.isFinite(q.asked_at) && q.asked_at > maxAt) maxAt = q.asked_at;
  }
  for (const m of Object.values(snap?.room_reads ?? {})) {
    if (m && typeof m.at === 'number' && Number.isFinite(m.at) && m.at > maxAt) maxAt = m.at;
  }
  return maxAt;
}

/* -- 跨端水位上报调度（1.5s 防抖 + 最长等待上限 + 失败指数退避重试 + 切后台/关页 keepalive 立即落库） ------ */

export const ROOM_READ_DEBOUNCE_MS = 1500;
const ROOM_READ_MAX_WAIT_MS = 3500;
const ROOM_READ_BATCH_MAX = 20;
const SENT_DEDUP_MS = 5000;
export const ROOM_READ_RETRY_BASE_MS = 2000;
export const ROOM_READ_RETRY_MAX_MS = 30_000;
export const ROOM_READ_RETRY_MAX = 5;

export interface RoomReadSyncDeps {
  send?: (req: RoomReadRequest) => Promise<unknown>;
  sendKeepalive?: (req: RoomReadRequest) => void;
  debounceMs?: number;
  onSuccess?: () => void;
  onError?: (err: unknown) => void;
}

let defaultSend: ((req: RoomReadRequest) => Promise<unknown>) | null = null;
let defaultSendKeepalive: ((req: RoomReadRequest) => void) | null = null;

/** 由浏览器运行时（Shell / useFeedScroll）注入真实网络传输，保持 unread.ts 在纯 Node 单测中零 DOM/toolkit 依赖 */
export function registerRoomReadTransport(deps: Pick<RoomReadSyncDeps, 'send' | 'sendKeepalive'>): void {
  if (deps.send) defaultSend = deps.send;
  if (deps.sendKeepalive) defaultSendKeepalive = deps.sendKeepalive;
}

const pendingReadSync = new Map<string, RoomReadUpsertItem>();
const syncTimers = new Map<string, ReturnType<typeof setTimeout>>();
const firstQueuedAt = new Map<string, number>();
const retryCounts = new Map<string, number>();
const lastSentRead = new Map<string, { at: number; key: string; sentAt: number }>();
/** 刚发起防抖或尚未被服务端快照追平的乐观已读水位（常规宽限 10s，硬上限 20s 即使上报失败也无条件释放） */
const optimisticRoomReads = new Map<string, { mark: ReadMark; unread: number; expiresAt: number; hardExpiresAt: number }>();
export const OPTIMISTIC_HOLD_MS = 10_000;
export const OPTIMISTIC_MAX_HOLD_MS = 20_000;
let unloadHooked = false;

/** 校验 candidate 是否已被 existing 按服务端单调规则覆盖（同秒已有非空 key 时不再覆盖，避免来回翻转与冗余上报） */
function isMarkCoveredBy(existing: { at: number; key: string }, candidate: { at: number; key: string }): boolean {
  if (existing.at > candidate.at) return true;
  if (existing.at < candidate.at) return false;
  return Boolean(existing.key) || !candidate.key;
}

function buildReadPayload(items: RoomReadUpsertItem[]): RoomReadRequest {
  return items.length === 1 ? items[0] : { items: items.slice(0, ROOM_READ_BATCH_MAX) };
}

function ensureUnloadFlushHook(): void {
  if (unloadHooked || typeof window === 'undefined' || typeof document === 'undefined') return;
  unloadHooked = true;
  const onLeave = (): void => {
    flushRoomReadSync();
  };
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') onLeave();
  });
  window.addEventListener('pagehide', onLeave);
}

/** 将一条房间已读水位登记为待上报：默认 1.5s 防抖（含 3.5s 最大等待上限），失败按指数退避自动重排，immediate=true 立刻发送 */
export function scheduleRoomReadSync(
  roomKey: string,
  mark: ReadMark,
  opts?: RoomReadSyncDeps & { immediate?: boolean },
): void {
  if (!ROOM_KEY_RE.test(roomKey) || !Number.isFinite(mark.at) || mark.at < 0) return;
  ensureUnloadFlushHook();
  const nextTurnKey: string = mark.key ?? '';
  const prev: RoomReadUpsertItem | undefined = pendingReadSync.get(roomKey);
  const coveredByPrev: boolean = Boolean(
    prev && isMarkCoveredBy({ at: prev.read_at, key: prev.turn_key ?? '' }, { at: mark.at, key: nextTurnKey }),
  );
  if (coveredByPrev && !opts?.immediate && syncTimers.has(roomKey)) return;
  // 刚发过同水位或更高水位（服务端快照尚未追平）时跳过重复排程
  const recent = lastSentRead.get(roomKey);
  if (
    !opts?.immediate
    && !prev
    && recent
    && Date.now() - recent.sentAt < SENT_DEDUP_MS
    && isMarkCoveredBy(recent, { at: mark.at, key: nextTurnKey })
  ) {
    return;
  }
  const item: RoomReadUpsertItem = coveredByPrev && prev
    ? prev
    : {
        room_key: roomKey,
        turn_key: nextTurnKey || (prev && prev.read_at === mark.at ? prev.turn_key : ''),
        read_at: mark.at,
      };
  pendingReadSync.set(roomKey, item);
  if (!coveredByPrev) retryCounts.delete(roomKey);
  if (!firstQueuedAt.has(roomKey)) firstQueuedAt.set(roomKey, Date.now());
  const oldTimer = syncTimers.get(roomKey);
  if (oldTimer !== undefined) {
    clearTimeout(oldTimer);
    syncTimers.delete(roomKey);
  }
  const sendFn = opts?.send ?? defaultSend;
  const onSuccess = opts?.onSuccess;
  const onError = opts?.onError;
  let notifiedResult = false;
  const fire = (): void => {
    syncTimers.delete(roomKey);
    firstQueuedAt.delete(roomKey);
    const cur: RoomReadUpsertItem | undefined = pendingReadSync.get(roomKey);
    if (!cur || !sendFn) return;
    pendingReadSync.delete(roomKey);
    lastSentRead.set(roomKey, { at: cur.read_at, key: cur.turn_key ?? '', sentAt: Date.now() });
    void Promise.resolve(sendFn(cur)).then(
      () => {
        retryCounts.delete(roomKey);
        if (!notifiedResult) {
          notifiedResult = true;
          onSuccess?.();
        }
      },
      (err: unknown) => {
        lastSentRead.delete(roomKey);
        const existing: RoomReadUpsertItem | undefined = pendingReadSync.get(roomKey);
        if (!existing || !isMarkCoveredBy({ at: existing.read_at, key: existing.turn_key ?? '' }, { at: cur.read_at, key: cur.turn_key ?? '' })) {
          pendingReadSync.set(roomKey, cur);
        }
        if (!notifiedResult) {
          notifiedResult = true;
          onError?.(err);
        }
        const attempt: number = (retryCounts.get(roomKey) ?? 0) + 1;
        if (attempt <= ROOM_READ_RETRY_MAX) {
          retryCounts.set(roomKey, attempt);
          if (!syncTimers.has(roomKey) && pendingReadSync.has(roomKey)) {
            const backoff: number = Math.min(ROOM_READ_RETRY_MAX_MS, ROOM_READ_RETRY_BASE_MS * (2 ** (attempt - 1)));
            syncTimers.set(roomKey, setTimeout(fire, backoff));
          }
        } else {
          // 连续退避耗尽：立即解除乐观压制，避免角标长时间停留在假 0（待发项仍留待切后台 keepalive 兜底）
          retryCounts.delete(roomKey);
          optimisticRoomReads.delete(roomKey);
        }
      },
    );
  };
  if (opts?.immediate) {
    fire();
    return;
  }
  const elapsed: number = Date.now() - (firstQueuedAt.get(roomKey) ?? Date.now());
  const delay: number = opts?.debounceMs !== undefined
    ? opts.debounceMs
    : Math.max(0, Math.min(ROOM_READ_DEBOUNCE_MS, ROOM_READ_MAX_WAIT_MS - elapsed));
  syncTimers.set(roomKey, setTimeout(fire, delay));
}

/** 立即冲刷待上报的房间已读水位（切后台 / 关页用 keepalive；也可传指定 roomKey） */
export function flushRoomReadSync(
  opts?: RoomReadSyncDeps & { roomKey?: string },
): RoomReadUpsertItem[] {
  const keys: string[] = opts?.roomKey
    ? (pendingReadSync.has(opts.roomKey) ? [opts.roomKey] : [])
    : [...pendingReadSync.keys()];
  if (!keys.length) return [];
  const items: RoomReadUpsertItem[] = [];
  for (const k of keys) {
    const timer = syncTimers.get(k);
    if (timer !== undefined) {
      clearTimeout(timer);
      syncTimers.delete(k);
    }
    firstQueuedAt.delete(k);
    retryCounts.delete(k);
    const item = pendingReadSync.get(k);
    if (item) {
      pendingReadSync.delete(k);
      items.push(item);
    }
  }
  if (!items.length) return [];
  const keepaliveFn = opts?.sendKeepalive ?? defaultSendKeepalive;
  if (!keepaliveFn) return items;
  for (let i = 0; i < items.length; i += ROOM_READ_BATCH_MAX) {
    keepaliveFn(buildReadPayload(items.slice(i, i + ROOM_READ_BATCH_MAX)));
  }
  return items;
}

/** 单测专用：清空内存中的待上报水位与定时器 */
export function resetRoomReadSyncForTest(): void {
  for (const timer of syncTimers.values()) clearTimeout(timer);
  syncTimers.clear();
  pendingReadSync.clear();
  firstQueuedAt.clear();
  retryCounts.clear();
  lastSentRead.clear();
  optimisticRoomReads.clear();
}

/** 把本端防抖/在途的乐观已读水位叠加到新拉回的快照上，防止防抖窗口内轮询回弹旧未读数；超过硬上限无条件释放 */
export function overlayPendingRoomReads(snap: SnapshotResponse, nowMs: number = Date.now()): SnapshotResponse {
  if (!optimisticRoomReads.size) return snap;
  let nextReads: Record<string, ReadMark> | null = null;
  let nextUnread: Record<string, number> | null = null;
  for (const [rk, entry] of [...optimisticRoomReads.entries()]) {
    const srvMark: ReadMark | undefined = snap.room_reads?.[rk];
    if (srvMark && srvMark.at >= entry.mark.at) {
      optimisticRoomReads.delete(rk);
      continue;
    }
    if (nowMs >= entry.hardExpiresAt || (nowMs >= entry.expiresAt && !pendingReadSync.has(rk))) {
      optimisticRoomReads.delete(rk);
      continue;
    }
    const merged: ReadMark | null = mergeReadMark(srvMark, entry.mark);
    if (merged && !sameMark(srvMark, merged)) {
      nextReads ??= { ...(snap.room_reads ?? {}) };
      nextReads[rk] = merged;
    }
    const srvUnread: number | undefined = snap.room_unread?.[rk];
    if (srvUnread !== entry.unread) {
      nextUnread ??= { ...(snap.room_unread ?? {}) };
      nextUnread[rk] = entry.unread;
    }
  }
  if (!nextReads && !nextUnread) return snap;
  return {
    ...snap,
    ...(nextReads ? { room_reads: nextReads } : {}),
    ...(nextUnread ? { room_unread: nextUnread } : {}),
  };
}

/** 乐观推进 React Query 快照缓存里的 room_reads 与 room_unread，避免刚读完后侧栏和手机大厅角标滞留 */
export function applyOptimisticRoomRead(
  qc: QueryClient,
  roomKey: string,
  mark: ReadMark,
  remainingUnread = 0,
): void {
  if (!ROOM_KEY_RE.test(roomKey)) return;
  const clampedUnread: number = Math.max(0, Math.min(100, remainingUnread));
  const prevOpt = optimisticRoomReads.get(roomKey);
  const nextOptMark: ReadMark = mergeReadMark(prevOpt?.mark, mark) ?? mark;
  const now: number = Date.now();
  optimisticRoomReads.set(roomKey, {
    mark: nextOptMark,
    unread: clampedUnread,
    expiresAt: now + OPTIMISTIC_HOLD_MS,
    hardExpiresAt: now + OPTIMISTIC_MAX_HOLD_MS,
  });
  qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, (prev: SnapshotResponse | undefined) => {
    if (!prev) return prev;
    const prevReads: Record<string, ReadMark> = prev.room_reads ?? {};
    const merged: ReadMark | null = mergeReadMark(prevReads[roomKey], nextOptMark);
    if (!merged) return prev;
    const prevUnread: Record<string, number> = prev.room_unread ?? {};
    const readsSame: boolean = sameMark(prevReads[roomKey], merged);
    const unreadSame: boolean = prevUnread[roomKey] === clampedUnread;
    if (readsSame && unreadSame) return prev;
    return {
      ...prev,
      room_reads: { ...prevReads, [roomKey]: merged },
      room_unread: { ...prevUnread, [roomKey]: clampedUnread },
    };
  });
}
