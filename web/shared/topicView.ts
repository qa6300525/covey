/**
 * 话题视图统一口径（服务端与前端共用一处定义）：
 * 1. 优先直读 Bridge 推来的 topic.view；
 * 2. 旧库或旧版 Bridge 尚未推 view 时，按完全相同的四项产品口径回退派生：
 *    - 排队（queued）计入活跃与「在做」；
 *    - 失败或停住且未读不算「有结果没看」，在看板上归入「要你处理 / 停住了」，撤出看板则灰为已停止；
 *    - 专项负责人在跑、排队或等你时计入活跃与全站/专项计数；
 *    - 手动停止（cancelled）归入静默组（calm）。
 * 3. 专项负责人的 unseen 代表整个专项的「有结果」：专项里有子话题正常做完还没看，就算 unread_result，
 *    不管负责人自己在跑、在等你还是空闲（它的 tone、group 照旧）；点进专项页记为看过后 unseen 回到 false。
 */
import type { ProjectCounts, TopicKind, TopicView, TopicViewGroup } from './api.interface';

export type CanonicalTone = 'waiting' | 'stopped' | 'stuck' | 'result' | 'running' | 'queued' | 'done' | 'cancelled' | 'idle';

export const CANONICAL_TONES: readonly CanonicalTone[] = [
  'waiting', 'stopped', 'stuck', 'result', 'running', 'queued', 'done', 'cancelled', 'idle',
] as const;

export const VIEW_GROUPS: readonly TopicViewGroup[] = ['act', 'running', 'result', 'calm'] as const;

export const VIEW_SORT_KEYS: Record<CanonicalTone, number> = {
  waiting: 0,
  stopped: 1,
  stuck: 2,
  running: 3,
  queued: 4,
  result: 5,
  done: 6,
  cancelled: 7,
  idle: 8,
};

const STOP_WINDOW_S = 3 * 86400;

const LEGACY_STATE_TO_TONE: Record<string, CanonicalTone> = {
  等你: 'waiting',
  在做: 'running',
  排队: 'queued',
  失败: 'stopped',
  停住了: 'stopped',
  可能卡住: 'stuck',
  有结果: 'result',
  已停止: 'cancelled',
  空闲: 'idle',
};

export function isCanonicalTone(v: unknown): v is CanonicalTone {
  return typeof v === 'string' && (CANONICAL_TONES as readonly string[]).includes(v);
}

export function isTopicViewGroup(v: unknown): v is TopicViewGroup {
  return typeof v === 'string' && (VIEW_GROUPS as readonly string[]).includes(v);
}

export interface TopicViewInput {
  key?: string;
  kind?: TopicKind | string;
  state?: string | null;
  tone?: string | null;
  board?: string | null;
  unseen?: boolean;
  latest_status?: string | null;
  updated_at?: number;
  started_by?: { by?: string } | null;
  view?: TopicView | null;
}

export interface DeriveTopicViewOptions {
  /** 该话题当前存在 open 问题（覆盖状态为 waiting） */
  hasOpenQuestion?: boolean;
  /** 无 board 的旧数据用 3 天时间窗判停住（秒）；不传则停住按按下未撤算 */
  now?: number;
  /** 是否已到达线上实时快照；false（本地冷启缓存）时把 stuck 临时降回 running，不误报卡住 */
  live?: boolean;
}

export interface DerivedTopicView {
  tone: CanonicalTone;
  raw_tone: CanonicalTone;
  group: TopicViewGroup;
  pressing: boolean;
  live: boolean;
  unread_result: boolean;
  sort_key: number;
}

function legacyRawTone(t: TopicViewInput): CanonicalTone {
  if (isCanonicalTone(t.tone)) return t.tone;
  if (t.state === '做完') return t.unseen ? 'result' : 'done';
  return (t.state && LEGACY_STATE_TO_TONE[t.state]) || 'idle';
}

function fromRawTone(
  rawTone: CanonicalTone,
  kind: TopicKind,
  byMember: boolean,
  liveOnline: boolean,
): DerivedTopicView {
  const effective: CanonicalTone = !liveOnline && rawTone === 'stuck' ? 'running' : rawTone;
  const waiting: boolean = effective === 'waiting';
  const stoppedPressing: boolean = kind === 'topic' && effective === 'stopped';
  const stuckPressing: boolean = kind === 'topic' && effective === 'stuck';
  const unreadResult: boolean = kind === 'topic' && effective === 'result';
  const doing: boolean = effective === 'running' || effective === 'queued' || (kind !== 'topic' && effective === 'stuck');
  let group: TopicViewGroup = 'calm';
  if (waiting || stoppedPressing || stuckPressing) group = 'act';
  else if (doing) group = 'running';
  else if (unreadResult) group = 'result';
  const pressing: boolean = byMember ? false : group === 'act';
  return {
    tone: effective,
    raw_tone: rawTone,
    group,
    pressing,
    live: group !== 'calm',
    unread_result: unreadResult,
    sort_key: VIEW_SORT_KEYS[effective],
  };
}

/**
 * 统一解析话题视图：
 * - Bridge 推了 view 时直接采信 view（仅叠加实时 open 问题与冷启 !live 的 stuck 降级）；
 * - 旧数据缺 view 时走同一套四项口径回退计算；
 * - 专项负责人的 unread_result 只看它的 unseen（整个专项有没有做完没看的子话题），乐观记为看过把 unseen 改成 false 就立刻生效。
 */
export function resolveTopicView(t: TopicViewInput, opts: DeriveTopicViewOptions = {}): DerivedTopicView {
  const own: DerivedTopicView = resolveOwnView(t, opts);
  return t.kind === 'lead' ? { ...own, unread_result: t.unseen === true } : own;
}

function resolveOwnView(t: TopicViewInput, opts: DeriveTopicViewOptions): DerivedTopicView {
  const kind: TopicKind = t.kind === 'butler' ? 'butler' : t.kind === 'lead' ? 'lead' : 'topic';
  const byMember: boolean = t.started_by?.by === 'member';
  const liveOnline: boolean = opts.live !== false;

  if (opts.hasOpenQuestion) {
    return fromRawTone('waiting', kind, byMember, liveOnline);
  }

  const pushed: TopicView | null | undefined = t.view;
  if (pushed && isCanonicalTone(pushed.tone) && isTopicViewGroup(pushed.group)) {
    const rawTone: CanonicalTone = isCanonicalTone(pushed.raw_tone) ? pushed.raw_tone : pushed.tone;
    // 兼容前端乐观更新（seen / dismiss / answer 只原地改 tone / unseen / board 而不重写 view）：
    // 若这些字段已与推送的 view 产生漂移，回退到同一口径重算，确保乐观状态立刻生效。
    const optimisticDrift: boolean = (isCanonicalTone(t.tone) && t.tone !== rawTone)
      || (pushed.tone === 'result' && t.unseen === false)
      || (pushed.tone === 'stopped' && typeof t.board === 'string' && t.board !== 'stopped');
    if (!optimisticDrift) {
      if (!liveOnline && pushed.tone === 'stuck') {
        return {
          tone: 'running',
          raw_tone: rawTone,
          group: 'running',
          pressing: false,
          live: true,
          unread_result: false,
          sort_key: VIEW_SORT_KEYS.running,
        };
      }
      return {
        tone: pushed.tone,
        raw_tone: rawTone,
        group: pushed.group,
        pressing: byMember ? false : Boolean(pushed.pressing),
        live: Boolean(pushed.live),
        unread_result: kind === 'topic' && pushed.tone === 'result' && Boolean(pushed.unread_result),
        sort_key: typeof pushed.sort_key === 'number' && Number.isFinite(pushed.sort_key)
          ? pushed.sort_key
          : VIEW_SORT_KEYS[pushed.tone],
      };
    }
  }

  const raw: CanonicalTone = legacyRawTone(t);
  let displayTone: CanonicalTone = raw;
  if (kind === 'topic') {
    if (typeof t.board === 'string') {
      if (raw === 'stopped' && t.board !== 'stopped') displayTone = 'cancelled';
    } else if (raw === 'stopped' || (t.latest_status === 'failed' && raw !== 'waiting' && raw !== 'running' && raw !== 'stuck' && raw !== 'queued')) {
      const withinWindow: boolean = opts.now === undefined || (typeof t.updated_at === 'number' && opts.now - t.updated_at < STOP_WINDOW_S);
      displayTone = withinWindow ? 'stopped' : 'cancelled';
    }
  }
  const base: DerivedTopicView = fromRawTone(displayTone, kind, byMember, liveOnline);
  return { ...base, raw_tone: raw };
}

/** 服务端专项计数（统一直接数 view，成员与负责人在跑/排队/等你均计入） */
export interface ProjectCountEntry extends TopicViewInput {
  project_key: string | null;
}

export function countProjectTopics(
  entries: readonly ProjectCountEntry[],
  projectKey: string,
  openQuestionKeys?: ReadonlySet<string>,
): ProjectCounts {
  let topics = 0;
  let waiting = 0;
  let running = 0;
  for (const item of entries) {
    if ((item.project_key || null) !== projectKey) continue;
    const kind: TopicKind = item.kind === 'butler' ? 'butler' : item.kind === 'lead' ? 'lead' : 'topic';
    if (kind === 'butler') continue;
    if (kind === 'topic') topics += 1;
    const hasOpen: boolean = Boolean(item.key && openQuestionKeys?.has(item.key));
    const v: DerivedTopicView = resolveTopicView(item, { hasOpenQuestion: hasOpen });
    if (v.tone === 'waiting') {
      waiting += 1;
      // 负责人等你时专项照样在推进：同时计入在做（和前端 selectRoleActivity 同一口径）
      if (kind === 'lead') running += 1;
    } else if (v.group === 'running') running += 1;
  }
  return { topics, waiting, running };
}

/* ---- 专项、轮次与问题原料状态唯一解析口（避免各视图文件直接比对中文或底层枚举） ---- */

const OWNER_STOP_REASON = '主人停止';
const CLOSED_PROJECT_STATUSES: ReadonlySet<string> = new Set(['做完', '收起', '已取消']);
const FINISHABLE_PROJECT_STATUSES: ReadonlySet<string> = new Set(['在做', '等你', '停住', '收起']);
const STOPPABLE_PROJECT_STATUSES: ReadonlySet<string> = new Set(['在做', '等你']);

export interface ResolvedProjectStatus {
  halted: boolean;
  ownerStopped: boolean;
  finished: boolean;
  cancelled: boolean;
  folded: boolean;
  closed: boolean;
  canCreateTopic: boolean;
  canEditMeta: boolean;
  canFinish: boolean;
  canStop: boolean;
  tone: CanonicalTone | '';
  haltText: string;
}

/** 网页上点了「重新打开专项」「继续」（reopen）、「停止」（project_stop）后，Covey 推回新状态之前专项先画成的样子（pendingOps 的乐观叠加），
 * 和这一步算不算已经被 Covey 推回的状态盖过（收敛）。字和 Covey web_collect.py project_state 写的一样 */
export const REOPENED_PROJECT = { status: '在做', status_reason: '' } as const;
export const OWNER_STOPPED_PROJECT = { status: '停住', status_reason: OWNER_STOP_REASON } as const;
/** 重开要改的：做完、收起、停住（不管谁停的）；已取消的 Covey 不让重开 */
export const reopenable = (p: { status: string; status_reason?: string }): boolean => {
  const st = resolveProjectStatus(p);
  return st.finished || st.folded || st.halted || st.ownerStopped;
};

export function resolveProjectStatus(p: { status: string; status_reason?: string }): ResolvedProjectStatus {
  const status: string = p.status || '';
  const reason: string = p.status_reason || '';
  const paused: boolean = status === '停住';
  const halted: boolean = paused && reason !== OWNER_STOP_REASON;
  const ownerStopped: boolean = paused && reason === OWNER_STOP_REASON;
  const finished: boolean = status === '做完';
  const cancelled: boolean = status === '已取消';
  const folded: boolean = status === '收起';
  const tone: CanonicalTone | '' = paused
    ? (halted ? 'stopped' : 'cancelled')
    : folded
      ? 'idle'
      : cancelled
        ? 'cancelled'
        : '';
  const haltText: string = halted
    ? (reason ? `停住了 · ${reason}` : '停住了')
    : (paused ? '已停止' : status);
  return {
    halted,
    ownerStopped,
    finished,
    cancelled,
    folded,
    closed: CLOSED_PROJECT_STATUSES.has(status),
    canCreateTopic: !finished && !cancelled,
    canEditMeta: !cancelled,
    canFinish: FINISHABLE_PROJECT_STATUSES.has(status),
    canStop: STOPPABLE_PROJECT_STATUSES.has(status),
    tone,
    haltText,
  };
}

const ENDED_TURN_STATUSES: ReadonlySet<string> = new Set(['done', 'failed', 'stopped', 'interrupted', 'cancelled']);

export const isOpenQuestion = (q: { state?: string | null; answered_at?: number | null }): boolean =>
  (q.state ? q.state === 'open' : !q.answered_at);
export const isHeldQuestion = (q: { state?: string | null }): boolean => q.state === 'held';
export const isAnsweredQuestion = (q: { state?: string | null; answered_at?: number | null }): boolean =>
  q.state === 'answered' || (!q.state && Boolean(q.answered_at));

export const isManualStoppedTurn = (status: string | null | undefined): boolean =>
  status === 'stopped' || status === 'cancelled';
export const isFailedTurn = (status: string | null | undefined): boolean =>
  status === 'failed' || status === 'interrupted';
export const isStuckTurn = (status: string | null | undefined): boolean => status === 'stuck';
export const isWaitingTurn = (status: string | null | undefined): boolean => status === 'waiting';
export const isEndedTurn = (status: string | null | undefined): boolean =>
  typeof status === 'string' && ENDED_TURN_STATUSES.has(status);
export const isRunningTurnStatus = (t: { role?: string | null; status?: string | null }): boolean =>
  t.role !== 'event' && t.status === 'running';
export const isDoneTurn = (status: string | null | undefined): boolean => status === 'done';

