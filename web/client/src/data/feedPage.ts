/* 话题对话、大厅的分段取数（T1081，契约 K2、K3）：首屏只取最近一段（话题 30 轮、大厅 40 条），往上翻到顶再按 before 取更早的一段，
 * 并进同一份缓存。增量（after）照旧按 key 合并。游标不进缓存（每次都变，放进去对话会每秒整段重画），在 hooks/use-workbench.ts 的模块变量里。
 * 纯函数，单测在 scripts/feed-page.test.mjs。 */
import type { CollabView, RoomReadMark, SyncTombstone, TurnView } from '@shared/api.interface';
import type { RoomWire, TurnsWire } from '@client/src/api/workbench';
import { equalTo } from '@client/src/lib/stable';
import { tombstoneApplies } from './snapshotMerge';

/** 响应里新建的小对象（话题头、问题、最近几条发件）和上一份内容一样（有限深度） */
const same = (a: unknown, b: unknown): boolean => equalTo(a, b, 6);

const bySeq = (a: TurnView, b: TurnView): number => a.seq - b.seq;

/**
 * 往上翻的下界（floor）：首屏和往上翻取到的那几段连着的最早处（话题是 seq，大厅和专项对话是时刻）。
 * `/api/room` 服务端会在保底并入在跑与等你轮次前先按常规分页窗口算好并返回 `floor`，前端优先采信它；
 * 仅当旧服务端未返回 `floor` 时由本模块跳过在跑与等你代理轮次兜底计算；话题对话的 seq 下界仍记在前端缓存上。
 * 增量（after）并进来的旧行与保底轮次均不拉早下界，避免中间那段历史被跳过漏拉。
 */
type Floor = { floor?: number };

function floorOf(r: object | undefined): number | undefined {
  const f: unknown = (r as Floor | undefined)?.floor;
  return typeof f === 'number' && Number.isFinite(f) ? f : undefined;
}

function minSeq(ts: readonly TurnView[]): number | undefined {
  let min: number | undefined;
  for (const t of ts) if (min === undefined || t.seq < min) min = t.seq;
  return min;
}

function minAt(ts: readonly TurnView[]): number | undefined {
  let min = Infinity;
  for (const t of ts) {
    const at: number = turnAt(t);
    if (at > 0 && at < min) min = at;
  }
  return Number.isFinite(min) ? min : undefined;
}

/** 两个下界里更早的那个（都没有是 undefined） */
function lower(a: number | undefined, b: number | undefined): number | undefined {
  return a === undefined ? b : b === undefined ? a : Math.min(a, b);
}

const verOf = (v: { ver?: number } | undefined | null): number =>
  (typeof v?.ver === 'number' && Number.isFinite(v.ver) && v.ver > 0 ? v.ver : 0);

/** 两段轮次按 key 与单调 ver 合并：两方都带 ver > 0 时旧 ver 不覆盖新 ver；没变的沿用原来的对象 */
function union(prev: readonly TurnView[], next: readonly TurnView[]): TurnView[] {
  const byKey = new Map<string, TurnView>(prev.map((t: TurnView) => [t.key, t]));
  for (const t of next) {
    const old: TurnView | undefined = byKey.get(t.key);
    const ov: number = verOf(old);
    const nv: number = verOf(t);
    if (old && ov > 0 && nv > 0 && nv < ov) continue;
    byKey.set(t.key, t);
  }
  return [...byKey.values()];
}

/** 用响应附带的删除墓碑移除已删轮次（按 ver 校验，不删掉新建的更高版本）；没有要删的直接复用原数组引用 */
function applyTurnTombstones(turns: TurnView[], deleted: readonly SyncTombstone[] | undefined): TurnView[] {
  if (!deleted?.length || !turns.length) return turns;
  const del = new Map<string, number>();
  for (const d of deleted) {
    if (d.type !== 'turn' || !d.key) continue;
    const v: number = verOf(d);
    const old: number | undefined = del.get(d.key);
    if (old === undefined || v >= old) del.set(d.key, v);
  }
  if (!del.size) return turns;
  const out: TurnView[] = turns.filter((t: TurnView) => {
    const dv: number | undefined = del.get(t.key);
    return dv === undefined || !tombstoneApplies(t, dv);
  });
  return out.length === turns.length ? turns : out;
}

/** 一样的两个数组（逐个是同一个对象）：沿用上一份，免得依赖它的组件白重算 */
function sameList<T>(a: readonly T[], b: readonly T[]): boolean {
  return a.length === b.length && a.every((x: T, i: number) => x === b[i]);
}

function withoutCursor<T extends { cursor?: string | null; deleted?: unknown }>(r: T): Omit<T, 'cursor' | 'deleted'> {
  const { cursor: _cursor, deleted: _deleted, ...rest } = r;
  return rest;
}

/**
 * 剪掉 seq 比 lastSeq 大的轮次：服务端按话题的 last_seq 删掉推丢了的旧行（在跑时按“轮数 + 1”推的一轮，回答进来后落在更前的编号上），
 * 增量不说删除，不剪的话那条“在跑”一直留在页面上，停止钮、补充模式跟着它。没带 last_seq（旧服务端）或没有要剪的，原样还回去
 */
export function cutAfter(turns: TurnView[], lastSeq: number | undefined): TurnView[] {
  if (typeof lastSeq !== 'number' || !turns.some((t: TurnView) => t.seq > lastSeq)) return turns;
  return turns.filter((t: TurnView) => t.seq <= lastSeq);
}

/**
 * 话题的增量（after）并进上一份：上一份里 seq 比响应的 last_seq 大的先剪掉（cutAfter），再按 key 合并、按 seq 排，响应里带回来的行
 * 照收（它们服务端还有）；协作按 key 合并；话题、问题、发件、记忆照响应的；
 * 还有没有更早的（has_more）沿用上一份（增量不管更早的）。没有上一份就是响应自己。游标不留在缓存里。
 */
export function mergeTurnsInc(prev: TurnsWire | undefined, res: TurnsWire): TurnsWire {
  const own = withoutCursor(res);
  if (!prev) return own;
  const cut: TurnView[] = cutAfter(prev.turns, res.last_seq);
  const kept: TurnView[] = applyTurnTombstones(cut, res.deleted);
  const nextTopic = verOf(prev.topic) > 0 && verOf(res.topic) > 0 && verOf(res.topic) < verOf(prev.topic)
    ? prev.topic
    : res.topic;
  let nextQuestion = res.question;
  if (prev.question && nextQuestion && prev.question.token === nextQuestion.token
    && verOf(prev.question) > 0 && verOf(nextQuestion) > 0 && verOf(nextQuestion) < verOf(prev.question)) {
    nextQuestion = prev.question;
  }
  if (nextQuestion && res.deleted?.some((d: SyncTombstone) => d.type === 'question' && d.key === nextQuestion?.token && tombstoneApplies(nextQuestion, verOf(d)))) {
    nextQuestion = null;
  }
  const incomingTurns: TurnView[] = applyTurnTombstones(res.turns, res.deleted);
  // 零变更短路：没有新轮次、没有裁剪与墓碑删除，话题、问题、发件、协作、记忆都和上一份一样：直接还上一份
  if (!incomingTurns.length && kept === prev.turns && same(prev.topic, nextTopic) && same(prev.question, nextQuestion)
    && same(prev.outbox, res.outbox) && (!res.collabs?.length) && same(prev.memory, res.memory)) return prev;
  const merged: TurnView[] = union(kept, incomingTurns).sort(bySeq);
  const turns: TurnView[] = sameList(merged, prev.turns) ? prev.turns : merged;
  const collabs: CollabView[] | undefined = prev.collabs || res.collabs ? mergeCollabs(prev.collabs, res.collabs) : undefined;
  // 增量只管新的，不管还有没有更早的：has_more 一律沿用上一份（新服务端在 after 响应里带不带它都一样），往上翻的下界也是（floor）
  const floor: number | undefined = floorOf(prev) ?? minSeq(prev.turns);
  const { has_more: _hm, ...rest } = {
    ...own,
    topic: nextTopic,
    question: nextQuestion,
    turns,
    ...(collabs?.length ? { collabs } : {}),
    ...(floor === undefined ? {} : { floor }),
  };
  return (prev.has_more === undefined ? rest : { ...rest, has_more: prev.has_more }) as TurnsWire;
}

/** 往上翻取到的更早一段并进来：轮次合并排好；话题、问题、发件照上一份（它们是最新的）；has_more 照这一段的（旧服务端没有就是没有更多） */
export function mergeTurnsOlder(prev: TurnsWire, res: TurnsWire): TurnsWire {
  const turns: TurnView[] = union(res.turns, prev.turns).sort(bySeq);
  const floor: number | undefined = lower(floorOf(prev) ?? minSeq(prev.turns), minSeq(res.turns));
  return { ...prev, turns, has_more: res.has_more === true && res.turns.length > 0, ...(floor === undefined ? {} : { floor }) } as TurnsWire;
}

/** 往上翻的起点：往上翻的下界（floor），没有就是已有的最小 seq（取 seq 比它小的）；没有轮次是 null */
export function olderTurnsBefore(prev: TurnsWire | undefined): number | null {
  if (!prev || !prev.turns.length) return null;
  return floorOf(prev) ?? minSeq(prev.turns) ?? null;
}

/** 增量轮询返回了不同管家（两端均非空且不同）或管家刚从空值恢复时，需要补拉一页完整首屏再合并，避免拿空增量盖掉历史或漏掉管家轮次 */
export function roomNeedsFullRefetch(prev: Pick<RoomWire, 'butler_key'> | undefined, res: Pick<RoomWire, 'butler_key'>): boolean {
  if (!prev) return false;
  if (prev.butler_key && res.butler_key && prev.butler_key !== res.butler_key) return true;
  return !prev.butler_key && Boolean(res.butler_key);
}

const isLiveAgentTurn = (t: TurnView): boolean =>
  t.role !== 'owner' && t.role !== 'event' && t.status === 'running';

/** 首屏可能被服务端保底并入的非事件代理轮（在跑或等用户回答），计算常规分页下界时跳过 */
export const isRoomPinnedTurn = (t: TurnView): boolean =>
  t.role !== 'owner' && t.role !== 'event' && (t.status === 'running' || t.status === 'waiting');

export function roomFloorOf(r: object | undefined): number | undefined {
  const f: number | undefined = floorOf(r);
  return f !== undefined && f > 0 ? f : undefined;
}

/**
 * 房间未带服务端 floor 时的翻页下界兜底：跳过可能由首屏保底并入的早开工在跑或等用户代理轮，
 * 仅当整页全是这类轮次时回退到全表最早时刻，避免误判为没有起点。
 */
function roomMinAt(ts: readonly TurnView[]): number | undefined {
  let min = Infinity;
  for (const t of ts) {
    if (isRoomPinnedTurn(t)) continue;
    const at: number = turnAt(t);
    if (at > 0 && at < min) min = at;
  }
  return Number.isFinite(min) ? min : minAt(ts);
}

const runningRankBetter = (a: TurnView, b: TurnView): boolean => {
  if (a.seq !== b.seq) return a.seq > b.seq;
  const av: number = verOf(a);
  const bv: number = verOf(b);
  if (av !== bv) return av > bv;
  const at: number = a.started_at ?? a.ended_at ?? 0;
  const bt: number = b.started_at ?? b.ended_at ?? 0;
  if (at !== bt) return at > bt;
  return a.key > b.key;
};

/**
 * 房间轮次按未过滤水位（last_seqs / last_seq）裁剪超出水位的旧行（如被过滤事件覆写的陈旧 running seq），
 * 响应本身带回的可见行照收；没有要裁剪时原样返回以保持引用稳定。
 */
export function cutRoomTurns(
  turns: TurnView[],
  lastSeq: number | undefined,
  lastSeqs: Record<string, number> | undefined,
  scopeKey?: string | null,
): TurnView[] {
  const hasMap: boolean = !!lastSeqs && Object.keys(lastSeqs).length > 0;
  if (!turns.length || (!hasMap && typeof lastSeq !== 'number')) return turns;
  let changed = false;
  const out: TurnView[] = [];
  for (const t of turns) {
    const tk: string = t.topic_key ?? '';
    const cap: number | undefined = hasMap && tk && typeof lastSeqs?.[tk] === 'number'
      ? lastSeqs[tk]
      : typeof lastSeq === 'number' && scopeKey && tk === scopeKey
        ? lastSeq
        : undefined;
    if (typeof cap === 'number' && t.seq > cap) {
      changed = true;
      continue;
    }
    out.push(t);
  }
  return changed ? out : turns;
}

/**
 * 房间轮次运行态去重：
 * 1) 同一话题下同一 job_id 已有非 running 终态轮次时，清退同 job_id 的残留 running 轮次；
 * 2) 同一 topic_key + track 最多保留最新一条 running 非事件轮，避免双在跑卡并存。
 */
export function dedupeRoomRunning(turns: TurnView[]): TurnView[] {
  if (!turns.length) return turns;
  const finishedJobs = new Set<string>();
  const bestByTrack = new Map<string, TurnView>();
  for (const t of turns) {
    const tk: string = t.topic_key ?? '';
    if (!isLiveAgentTurn(t)) {
      if (t.job_id) finishedJobs.add(`${tk}::${t.job_id}`);
      continue;
    }
    const groupKey = `${tk}::${t.track ?? 0}`;
    const prev: TurnView | undefined = bestByTrack.get(groupKey);
    if (!prev || runningRankBetter(t, prev)) bestByTrack.set(groupKey, t);
  }
  if (!bestByTrack.size) return turns;
  let changed = false;
  const out: TurnView[] = [];
  for (const t of turns) {
    if (!isLiveAgentTurn(t)) {
      out.push(t);
      continue;
    }
    const tk: string = t.topic_key ?? '';
    if (t.job_id && finishedJobs.has(`${tk}::${t.job_id}`)) {
      changed = true;
      continue;
    }
    const groupKey = `${tk}::${t.track ?? 0}`;
    if (bestByTrack.get(groupKey) !== t) {
      changed = true;
      continue;
    }
    out.push(t);
  }
  return changed ? out : turns;
}

export interface MergeRoomOptions {
  /** 首屏整页拉取（after 为空）：服务端保底带回全部在跑轮次，不在响应里的旧 running 行一律清退 */
  full?: boolean;
  /** 仅带单值 last_seq 时的兜底归属话题键（如专项负责人键或管家键） */
  scopeKey?: string | null;
}

const sameRoomRead = (a: RoomReadMark | null | undefined, b: RoomReadMark | null | undefined): boolean => {
  const na: RoomReadMark | null = a ?? null;
  const nb: RoomReadMark | null = b ?? null;
  if (na === nb) return true;
  return !!na && !!nb && na.key === nb.key && na.at === nb.at;
};

/** 房间增量（after）并进上一份：消费 last_seq / last_seqs / deleted 与 job_id 清退陈旧在跑行，
 *  轮次按 key 合并（同一轮的新内容覆盖旧的），协作按 key 合并，发件与服务端已读水位取最新的；has_more 沿用上一份。
 *  两端都有具体 butler_key 且不相等（真换了管家）时整份换掉；某次响应 butler_key 暂缺（null）或从 null 恢复时不丢弃已有历史 */
export function mergeRoomInc(prev: RoomWire | undefined, res: RoomWire, opts: MergeRoomOptions = {}): RoomWire {
  const { floor: _resFloor, ...cleanRes } = withoutCursor(res) as Omit<RoomWire, 'cursor' | 'deleted'> & Floor;
  const incomingBase: TurnView[] = dedupeRoomRunning(applyTurnTombstones(res.turns, res.deleted));
  const initialFloor: number | undefined = roomFloorOf(res) ?? roomMinAt(incomingBase);
  if (!prev) {
    return { ...cleanRes, turns: incomingBase, cursor: null, ...(initialFloor === undefined ? {} : { floor: initialFloor }) } as RoomWire;
  }
  if (prev.butler_key && res.butler_key && prev.butler_key !== res.butler_key) {
    return { ...cleanRes, turns: incomingBase, cursor: null, ...(initialFloor === undefined ? {} : { floor: initialFloor }) } as RoomWire;
  }
  const butlerKey: string | null = res.butler_key ?? prev.butler_key;
  const nextRoomRead: RoomReadMark | null | undefined = res.room_read !== undefined ? res.room_read : prev.room_read;
  const scopeKey: string | null = opts.scopeKey ?? butlerKey;
  let kept: TurnView[] = cutRoomTurns(prev.turns, res.last_seq, res.last_seqs, scopeKey);
  kept = applyTurnTombstones(kept, res.deleted);
  if (opts.full) {
    const liveKeys = new Set<string>();
    const liveJobs = new Set<string>();
    for (const t of incomingBase) {
      if (!isLiveAgentTurn(t)) continue;
      liveKeys.add(t.key);
      if (t.job_id) liveJobs.add(`${t.topic_key ?? ''}::${t.job_id}`);
    }
    if (kept.some((t: TurnView) => isLiveAgentTurn(t) && !liveKeys.has(t.key) && (!t.job_id || !liveJobs.has(`${t.topic_key ?? ''}::${t.job_id}`)))) {
      kept = kept.filter((t: TurnView) => !isLiveAgentTurn(t) || liveKeys.has(t.key) || (!!t.job_id && liveJobs.has(`${t.topic_key ?? ''}::${t.job_id}`)));
    }
  }
  const dedupedPrev: TurnView[] = dedupeRoomRunning(kept);
  // 零变更短路：没有新轮次、没有水位裁剪/墓碑/在跑清退、没有新协作，发件、管家键与已读水位也一样：还上一份
  if (
    butlerKey === prev.butler_key
    && !incomingBase.length
    && dedupedPrev === prev.turns
    && !res.collabs?.length
    && same(prev.outbox, res.outbox)
    && sameRoomRead(prev.room_read, nextRoomRead)
  ) return prev;
  const merged: TurnView[] = dedupeRoomRunning(union(dedupedPrev, incomingBase));
  const turns: TurnView[] = sameList(merged, prev.turns) ? prev.turns : merged;
  const collabs: CollabView[] | undefined = prev.collabs || res.collabs ? mergeCollabs(prev.collabs, res.collabs) : undefined;
  // 往上翻的下界照上一份：增量带回的旧行不拉低它（floor）；若上一份无常规下界且本次是完整首屏，则采用本次首屏下界
  const floor: number | undefined = roomFloorOf(prev) ?? roomMinAt(prev.turns) ?? (opts.full ? initialFloor : undefined);
  const { has_more: _hm, ...rest } = {
    ...cleanRes,
    butler_key: butlerKey,
    turns,
    cursor: null,
    ...(nextRoomRead !== undefined ? { room_read: nextRoomRead } : {}),
    ...(collabs?.length ? { collabs } : {}),
    ...(floor === undefined ? {} : { floor }),
  };
  const hasMore: boolean | undefined = prev.has_more === true || res.has_more === true ? true : prev.has_more;
  return (hasMore === undefined ? rest : { ...rest, has_more: hasMore }) as RoomWire;
}

/** 大厅往上翻取到的更早一段：轮次合并，发件、协作照上一份；has_more 照这一段的；往上翻的下界到这一段的最早处 */
export function mergeRoomOlder(prev: RoomWire, res: RoomWire): RoomWire {
  const floor: number | undefined = lower(roomFloorOf(prev) ?? roomMinAt(prev.turns), roomFloorOf(res) ?? minAt(res.turns));
  return { ...prev, turns: union(res.turns, prev.turns), has_more: res.has_more === true && res.turns.length > 0,
    ...(floor === undefined ? {} : { floor }) } as RoomWire;
}

/** 大厅（和专项对话）往上翻的起点（秒）：往上翻的下界（floor），没有就是已有常规轮次里最早的时刻（同 turnAt）；没有轮次是 null */
export function olderRoomBefore(prev: RoomWire | undefined): number | null {
  if (!prev || !prev.turns.length) return null;
  return roomFloorOf(prev) ?? roomMinAt(prev.turns) ?? null;
}

/**
 * 首屏、预取只拿到最近一段（服务端认 limit 时）时，缓存里那份的 has_more 才可信；旧服务端回的是最近 200 轮、没有 has_more，
 * 当没有更早的（和以前一样，往上翻到顶就是到顶）
 */
export const hasOlder = (r: { has_more?: boolean } | undefined): boolean => r?.has_more === true;

interface HydratableGist {
  essence?: string;
  goal?: string;
  involves?: string;
  changed?: string;
  related?: unknown;
  updated_at?: number;
}

interface HydratableTopic {
  config?: unknown;
  session?: unknown;
  repos?: unknown;
  actions?: unknown;
  context?: unknown;
  queued_jobs?: unknown;
  queued_total?: unknown;
  progress?: unknown;
  latest_failure?: unknown;
  gist?: HydratableGist;
}

function needFullGist(t: HydratableGist | undefined, full: HydratableGist | undefined): boolean {
  if (!full) return false;
  if (!t) return true;
  if ((full.involves && !t.involves) || (full.changed && !t.changed) || (full.related && !t.related)
    || (full.updated_at !== undefined && t.updated_at === undefined) || (full.goal && !t.goal)) return true;
  if (full.essence && (!t.essence || full.essence.length > t.essence.length)) return true;
  return false;
}

/**
 * 首屏轻快照（compact=1）对普通话题剥离了详情字段（config、session、repos、actions、context、queued_jobs、progress、
 * latest_failure 与完整 gist）；打开话题页时自动用 /api/topics/:key/turns 返回的完整 topic 补齐，
 * 快照里已有的新鲜字段优先保留；无缺口时原样返回以保持引用稳定。
 */
export function withTurnsConfig<T extends HydratableTopic>(
  t: T | undefined,
  full: HydratableTopic | undefined,
): T | undefined {
  if (!t || !full) return t;
  const needConfig: boolean = t.config === undefined && full.config !== undefined;
  const needSession: boolean = t.session === undefined && full.session !== undefined;
  const needRepos: boolean = t.repos === undefined && full.repos !== undefined;
  const needActions: boolean = t.actions === undefined && full.actions !== undefined;
  const needContext: boolean = (t.context === undefined || t.context === null) && full.context !== undefined && full.context !== null;
  const needQueuedJobs: boolean = t.queued_jobs === undefined && full.queued_jobs !== undefined;
  const needQueuedTotal: boolean = t.queued_total === undefined && full.queued_total !== undefined;
  const needProgress: boolean = t.progress === undefined && full.progress !== undefined;
  const needFailure: boolean = t.latest_failure === undefined && full.latest_failure !== undefined;
  const needGist: boolean = needFullGist(t.gist, full.gist);
  if (!needConfig && !needSession && !needRepos && !needActions && !needContext
    && !needQueuedJobs && !needQueuedTotal && !needProgress && !needFailure && !needGist) return t;
  return {
    ...t,
    ...(needConfig ? { config: full.config } : {}),
    ...(needSession ? { session: full.session } : {}),
    ...(needRepos ? { repos: full.repos } : {}),
    ...(needActions ? { actions: full.actions } : {}),
    ...(needContext ? { context: full.context } : {}),
    ...(needQueuedJobs ? { queued_jobs: full.queued_jobs } : {}),
    ...(needQueuedTotal ? { queued_total: full.queued_total } : {}),
    ...(needProgress ? { progress: full.progress } : {}),
    ...(needFailure ? { latest_failure: full.latest_failure } : {}),
    ...(needGist ? { gist: full.gist } : {}),
  } as T;
}

/** 按 key 合并两份协作（后来的覆盖先来的），最近动过的在前 */
export function mergeCollabs(prev: readonly CollabView[] | undefined, next: readonly CollabView[] | undefined): CollabView[] {
  const by = new Map<string, CollabView>();
  for (const c of prev ?? []) by.set(c.key, c);
  for (const c of next ?? []) by.set(c.key, c);
  return [...by.values()].sort((a: CollabView, b: CollabView) => b.updated_at - a.updated_at);
}

/** 一轮在时间线上的时刻：优先使用 v83 服务端权威 room_at，其次 relayed_at，最后按角色取开始或结束时刻 */
export function turnAt(t: TurnView): number {
  if (typeof t.room_at === 'number' && Number.isFinite(t.room_at) && t.room_at > 0) return t.room_at;
  if (t.relayed_at) return t.relayed_at;
  if (t.role === 'owner') return t.started_at ?? t.ended_at ?? 0;
  return t.ended_at || t.started_at || 0;
}

/** 计算一次房间轮询应采用的游标与合并方式：冷启缓存首拉整页替换，其余（含全部动态只看未读）均走游标增量合并，保留已翻出的历史页 */
export function resolveRoomPollStrategy(prev: RoomWire | undefined, seeded: boolean, prevCursor: string | null): { after: string | null; replaceAll: boolean } {
  if (seeded) return { after: null, replaceAll: true };
  return { after: prev ? prevCursor : null, replaceAll: false };
}

/** 合并一次房间轮询结果：冷启首拉整页替换，增量轮询保留已有历史页（含只看未读模式下已往上翻出的更早页） */
export function mergeRoomPollResult(
  prev: RoomWire | undefined,
  res: RoomWire,
  opts: { seeded: boolean; after: string | null; scopeKey: string | null },
): RoomWire {
  if (opts.seeded) return mergeRoomInc(undefined, res, { full: true, scopeKey: opts.scopeKey });
  return mergeRoomInc(prev, res, { full: !opts.after, scopeKey: opts.scopeKey });
}
