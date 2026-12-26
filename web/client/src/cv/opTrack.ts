/* 网页发给 Covey 的操作发出去以后怎么等、等到什么再拉什么（T765 F1）：全是纯函数，网络、定时器、缓存都从 deps 传进来，
 * 所以节奏和状态能在单测里用假时钟走一遍（scripts/op-track.test.mjs）。接真请求和 react-query 的在 sendOp.ts。 */
import type { OutboxRequest, OutboxStatus, OutboxView, QuestionView, RoomResponse, SnapshotResponse, SnapshotTopic, StopPayload, TurnsResponse, TurnView } from '@shared/api.interface';
import { normalizeJobId } from '@shared/liveStage';
import { OP_WAIT_MS } from './opWords';

/** 带给服务端的 wait（秒）：新服务端最多挂这么久等回执，旧服务端不认、马上回 */
export const SERVER_WAIT_S = 5;

/** 第 i 次问回执之前隔多久：第一次马上问，头 4 次 250 毫秒，到约 11 秒是 500 毫秒，之后 1 秒 */
export const pollGap = (i: number): number => (i === 0 ? 0 : i < 4 ? 250 : i < 20 ? 500 : 1000);

/** 不在乎结果的操作（seen：记为看过）怎么问回执（T1081）：不挂长轮询，隔一会儿问一次 */
export const QUIET_WAIT_S = 0;
export const quietGap = (i: number): number => (i === 0 ? 1500 : i < 3 ? 3000 : 10000);
export const QUIET_MS = OP_WAIT_MS;

/** 回执到了以后，取这个话题的轮次最多再取多久、隔多久 */
export const SETTLE_MS = 3000;
export const SETTLE_GAP_MS = 500;
/** 没有“预期的新状态”可看的操作，回执后再补取几次 */
export const SETTLE_BLIND = 2;
/**
 * 回执只说“已转交”、新状态要等后台真做完才推来的操作，回执后跟得久一些（T1130）：stop 的回执是“已转给任务进程停止”，
 * 任务进程停下、记录写成已停止、Covey 推来，实测要回执后 1.5–10 秒；最多跟 15 秒，看到预期的新状态就停。
 */
export const SETTLE_LONG: Readonly<Record<string, number>> = { stop: 15000, stop_and_retry: 15000, stop_and_switch: 15000 };
/** 这种操作回执后最多跟多久 */
export const settleMs = (kind: string): number => SETTLE_LONG[kind] ?? SETTLE_MS;

/** 要取的数据：一个话题的轮次、大厅、快照、设置、整理建议、主记忆、版本与更新、账号与额度、周期任务 */
export type Pull =
  | { t: 'turns'; key: string }
  | { t: 'room' }
  | { t: 'snapshot' }
  | { t: 'settings' }
  | { t: 'tidy' }
  | { t: 'memory' }
  | { t: 'upgrade' }
  | { t: 'quota' }
  | { t: 'schedules' };

export const isMemoryPullKey = (key: readonly unknown[]): boolean =>
  key[0] === 'memory' && (key.length === 1 || (key.length === 2 && key[1] === 'memory:index'));

export const pullId = (p: Pull): string => (p.t === 'turns' ? `turns:${p.key}` : p.t);

const BUTLER_MODEL_SETTINGS_KINDS: ReadonlySet<string> = new Set([
  'bridge_main_harness',
  'bridge_main_provider',
  'bridge_main_model',
  'bridge_main_effort',
  'bridge_main_redaction',
]);

/**
 * 这条操作回执以后要取的：先一次取齐 all，之后每 500 毫秒只取 follow。seen、topic_pin 不用取。
 * turnsActive：这个话题的页面开着。没开着（看板上答题、不管了）改取快照看卡片变化。
 */
export function pullPlan(
  body: Pick<OutboxRequest, 'kind' | 'topic_key' | 'payload'>,
  turnsActive = true,
): { all: Pull[]; follow: Pull[]; done?: Pull[] } {
  const kind: string = body.kind;
  // seen、topic_pin（v59 置顶）：回执前 Covey 已把话题条目推上来，乐观更新也先改好了，不用再取
  if (kind === 'seen' || kind === 'topic_pin' || (kind === 'topic_archive' && body.topic_key)) return { all: [], follow: [] };
  if (kind === 'project_pin') return { all: [{ t: 'snapshot' }], follow: [] };
  const own: Pull[] = [];
  if (body.topic_key) own.push({ t: 'turns', key: body.topic_key });
  if (body.payload?.room === true) own.push({ t: 'room' });
  if (kind === 'settings') {
    if (body.payload?.what === 'model_pricing') {
      return { all: [{ t: 'settings' }, { t: 'quota' }], follow: [{ t: 'quota' }] };
    }
    const settingKind = typeof body.payload?.kind === 'string' ? body.payload.kind : '';
    if (BUTLER_MODEL_SETTINGS_KINDS.has(settingKind)) {
      return { all: [{ t: 'settings' }, { t: 'snapshot' }], follow: [] };
    }
    return { all: [{ t: 'settings' }], follow: [] };
  }
  if (kind === 'memory_edit') return { all: [{ t: 'memory' }], follow: [] };
  if (kind === 'upgrade') return { all: [{ t: 'upgrade' }], follow: [{ t: 'upgrade' }] };
  if (kind === 'quota_refresh') return { all: [{ t: 'quota' }], follow: [{ t: 'quota' }] };
  if (kind === 'schedule_save' || kind === 'schedule_remove') return { all: [{ t: 'schedules' }], follow: [{ t: 'schedules' }] };
  if (kind === 'tidy' || kind === 'tidy_decide') return { all: [{ t: 'tidy' }, { t: 'snapshot' }], follow: [{ t: 'tidy' }] };
  if (kind === 'forget' || kind === 'memory_fix') return { all: [{ t: 'snapshot' }], follow: [] };
  if (kind === 'launch') return { all: [{ t: 'snapshot' }], follow: [{ t: 'snapshot' }] };
  if (kind === 'switch') {
    return {
      all: [...own, { t: 'snapshot' }, { t: 'settings' }],
      follow: turnsActive ? own : [...own, { t: 'snapshot' }],
      done: [{ t: 'settings' }],
    };
  }
  // stop：轮次里看到停下以后再取一次快照（T1130）。页头、停止钮、侧栏读快照，不补这一下停止钮还要“正在停…”好几秒
  if (kind === 'stop' && turnsActive && own.length) return { all: [...own, { t: 'snapshot' }], follow: own, done: [{ t: 'snapshot' }] };
  return { all: [...own, { t: 'snapshot' }], follow: turnsActive ? own : [...own, { t: 'snapshot' }] };
}

/** 看缓存里“预期的新状态”到了没有 */
export interface View {
  turns?: TurnsResponse;
  room?: RoomResponse;
  snap?: SnapshotResponse;
}
export type Expect = (v: View) => boolean;

const bodyOf = (p: Record<string, unknown> | undefined, k: string): string => (typeof p?.[k] === 'string' ? (p[k] as string).trim() : '');
const isRunning = (t: TurnsResponse): boolean => t.topic.state === '在做' || t.turns.some((x) => x.status === 'running');
/** 快照里还算没停下的话题状态：在做、可能卡住、排队 */
const LIVE_TONES: ReadonlySet<string> = new Set(['running', 'stuck', 'queued']);

/** 停止回执返回 done 后若轮次仍短暂显示在跑，最多继续保持“正在停…”的毫秒数 */
export const STOP_HOLD_MS = 15_000;

export interface ActiveStopEntry {
  opId: string;
  targetJobId: string;
  posted: boolean;
  phase?: 'waiting' | 'done' | 'failed' | 'timeout';
  at: number;
}

/** 提取某话题当前正在运行的 agent 轮次任务号（正整数字符串），找不到返回空串 */
export function runningTargetJobId(
  turns: readonly Pick<TurnView, 'role' | 'status' | 'job_id' | 'topic_key'>[],
  topicKey?: string,
): string {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const t = turns[i];
    if (t.role === 'owner' || t.role === 'event' || t.status !== 'running') continue;
    if (topicKey && t.topic_key && t.topic_key !== topicKey) continue;
    const id: string = normalizeJobId(t.job_id);
    if (id) return id;
  }
  return '';
}

/** 构造发往 outbox 的停止 payload：有当前运行任务号时附带 target_job_id，防止排队接棒串号 */
export function buildStopPayload(roomLead: boolean, targetJobId: string): StopPayload & Record<string, unknown> {
  const id: string = normalizeJobId(targetJobId);
  return {
    ...(roomLead ? { room: true } : {}),
    ...(id ? { target_job_id: id } : {}),
  };
}

/** 判断某条在途停止记录是否精准命中当前运行轮的 job_id（供过程卡立刻展示乐观“正在停…”且不错贴下一轮） */
export function matchActiveStopForTurn(
  entry: ActiveStopEntry | undefined,
  jobId: string | number | null | undefined,
  nowMs: number = Date.now(),
): boolean {
  if (!entry) return false;
  if (entry.phase === 'failed' || entry.phase === 'timeout') return false;
  const turnJob: string = normalizeJobId(jobId);
  const targetJob: string = normalizeJobId(entry.targetJobId);
  if (!turnJob || !targetJob || targetJob !== turnJob) return false;
  if (entry.phase === 'done' && nowMs - entry.at >= STOP_HOLD_MS) return false;
  return true;
}

/** 计算当前停止按钮是否应处于“正在停…”锁定态：按 target_job_id 与 progress.job_id 单调隔离，切轮绝不锁死新轮 */
export function computeStoppingState(opts: {
  running: boolean;
  topicKey?: string;
  liveJob: string;
  outbox: readonly Pick<OutboxView, 'kind' | 'state' | 'payload' | 'topic_key'>[];
  turnStopping: boolean;
  topicStopping?: boolean;
  /** 快照 progress.job_id：与 liveJob 不一致时说明快照滞后于已切轮的新任务，不锁新按钮 */
  topicProgressJob?: number | string | null;
  /** 当前会话是否已有实时运行中轮次：有实时轮次且轮次未标 stopping 时，不被无 job_id 的滞后快照反锁 */
  hasLiveTurn?: boolean;
  stopOp: { id: string; posted: boolean; job: string } | null;
  stopPhase?: string;
  stopAt?: number;
  nowMs: number;
}): boolean {
  const liveJob: string = normalizeJobId(opts.liveJob);
  const stopPending: boolean = opts.outbox.some((o) => {
    if (
      o.kind !== 'stop'
      || o.state !== 'new'
      || (opts.topicKey && o.topic_key && o.topic_key !== opts.topicKey)
      || o.payload?.job_id
      || o.payload?.collab
    ) {
      return false;
    }
    const target: string = normalizeJobId(o.payload?.target_job_id);
    return !liveJob || !target || target === liveJob;
  });
  const progJob: string = normalizeJobId(opts.topicProgressJob);
  const effectiveTopicStopping: boolean = Boolean(
    opts.topicStopping
    && (!progJob || !liveJob || progJob === liveJob)
    && (!opts.hasLiveTurn || opts.turnStopping || (Boolean(progJob) && progJob === liveJob)),
  );
  const askedStop: boolean = opts.running && (effectiveTopicStopping || opts.turnStopping);
  const stopOpJob: string = normalizeJobId(opts.stopOp?.job);
  const snapHandedOver: boolean = Boolean(stopOpJob && progJob && Number(progJob) > Number(stopOpJob));
  const opHeld: boolean = Boolean(
    opts.stopOp
    && !snapHandedOver
    && (!stopOpJob || !liveJob || stopOpJob === liveJob)
    && (
      !opts.stopOp.posted
      || opts.stopPhase === 'waiting'
      || (opts.stopPhase === 'done' && opts.running && opts.stopAt !== undefined && opts.nowMs - opts.stopAt < STOP_HOLD_MS)
    ),
  );
  return stopPending || askedStop || opHeld;
}

/** 房间轮次是否已证明某条停止操作收敛：对应 targetJobId 已落为非运行态，或同一话题已被新 job_id 接棒运行 */
export function isStopConvergedInRoom(
  room: Pick<RoomResponse, 'turns'> | undefined,
  topicKey: string,
  targetJobId: unknown,
): boolean {
  const target: string = normalizeJobId(targetJobId);
  if (!room || !topicKey || !target) return false;
  let sawTargetRunning = false;
  let sawTargetEnded = false;
  let sawOtherRunning = false;
  for (const t of room.turns) {
    if (t.role === 'owner' || t.role === 'event') continue;
    if (t.topic_key && t.topic_key !== topicKey) continue;
    const jid: string = normalizeJobId(t.job_id);
    if (t.status === 'running') {
      if (jid === target) sawTargetRunning = true;
      else if (jid) sawOtherRunning = true;
    } else if (jid === target) {
      sawTargetEnded = true;
    }
  }
  if (sawTargetRunning) return false;
  return sawTargetEnded || sawOtherRunning;
}

/** 快照是否已证明某条停止操作收敛：仅当 progress.job_id 严格大于 targetJobId 时才判已接棒收敛（防滞后旧快照误清刚对新轮点的停） */
export function isStopConvergedBySnapshot(
  topic: Pick<SnapshotTopic, 'state' | 'tone' | 'progress'> | undefined,
  targetJobId: unknown,
  hasOpenQuestion = false,
): boolean {
  if (!topic) return !hasOpenQuestion;
  const progJob: string = normalizeJobId(topic.progress?.job_id);
  const targetJob: string = normalizeJobId(targetJobId);
  if (targetJob && progJob && Number(progJob) > Number(targetJob)) return true;
  return !LIVE_TONES.has(topic.tone ?? '') && topic.state !== '在做' && !hasOpenQuestion;
}

export function expectation(
  body: Pick<OutboxRequest, 'op_id' | 'kind' | 'topic_key' | 'payload'>,
  before: ReadonlySet<string>,
  receipt = '',
): Expect | null {
  const p: Record<string, unknown> | undefined = body.payload;
  switch (body.kind) {
    case 'say': {
      const text: string = bodyOf(p, 'text');
      const mine = (turns: ReadonlyArray<{ key: string; role: string; body: string }> | undefined): boolean =>
        !!turns?.some((t) => !before.has(t.key) && (t.key === `ob-${body.op_id}` || (t.role === 'owner' && (text ? t.body.trim().startsWith(text) : true))));
      return (v: View): boolean => mine(v.turns?.turns) || mine(v.room?.turns);
    }
    case 'answer': {
      const token: string = bodyOf(p, 'token');
      const open = (v: View): boolean | null =>
        v.turns ? !!v.turns.question && v.turns.question.token === token && v.turns.question.state === 'open'
          : v.snap ? v.snap.questions.some((q) => q.token === token) : null;
      if (p?.restore === true) return (v: View): boolean => open(v) === true;
      return (v: View): boolean => open(v) === false;
    }
    case 'stop': {
      if (p?.collab) return null;
      // 话题页开着看它的轮次；房间页看 room 轮次；没开着（看板、专项页上停的）看快照里这个话题还在不在做、排队。
      // 目标任务号优先取点击时绑定的 target_job_id，兼容回执文本“已转给任务进程停止 #4”：
      // 那个任务不在跑且被新任务号接棒，或快照 progress.job_id > targetJob 时立即收敛。
      const key: string = body.topic_key ?? '';
      const targetJob: string = normalizeJobId(p?.target_job_id) || normalizeJobId(/#(\d+)/u.exec(receipt)?.[1]);
      return (v: View): boolean => {
        if (v.turns) {
          const live = v.turns.turns.filter((x) => x.role !== 'event' && x.status === 'running');
          const targetRunning: boolean = Boolean(targetJob && live.some((x) => normalizeJobId(x.job_id) === targetJob));
          // 目标任务不再运行且已有新任务号接棒时直接收敛（跳过 open question 检查：新轮提出的问题不代表旧 stop 未落地）
          if (
            targetJob
            && !targetRunning
            && live.some((x) => {
              const jid: string = normalizeJobId(x.job_id);
              return Boolean(jid && jid !== targetJob);
            })
          ) {
            return true;
          }
          const ended: boolean = targetJob
            ? !targetRunning && (live.length > 0 || v.turns.topic.state !== '在做')
            : !isRunning(v.turns);
          return ended && v.turns.question?.state !== 'open';
        }
        if (v.room && targetJob && key) {
          const roomTargetRunning: boolean = v.room.turns.some(
            (x) =>
              x.role !== 'owner'
              && x.role !== 'event'
              && (!x.topic_key || x.topic_key === key)
              && x.status === 'running'
              && normalizeJobId(x.job_id) === targetJob,
          );
          if (roomTargetRunning) return false;
          if (isStopConvergedInRoom(v.room, key, targetJob)) return true;
        }
        if (!v.snap) return false;
        const t = v.snap.topics.find((x) => x.key === key);
        const hasOpenQ: boolean = v.snap.questions.some((q) => q.topic_key === key);
        return isStopConvergedBySnapshot(t, targetJob, hasOpenQ);
      };
    }
    case 'recover': {
      const action: string = bodyOf(p, 'action');
      if (action === 'stop_auto_retry') return null;
      return (v: View): boolean => !!v.turns && (v.turns.topic.state === '在做' || v.turns.turns.some((t) => !before.has(t.key)));
    }
    case 'dismiss':
      return (v: View): boolean => {
        const t = v.snap?.topics.find((x) => x.key === body.topic_key);
        return !!v.snap && (!t || !t.board);
      };
    case 'launch': {
      const num: number = Number(/T(\d+)/u.exec(receipt)?.[1] ?? 0);
      return num ? (v: View): boolean => !!v.snap?.topics.some((t) => t.number === num && t.kind === 'topic') : null;
    }
    default:
      return null;
  }
}

/* ---------- 乐观更新（T876 + v59 topic_pin） ---------- */

export function optimisticTopic(
  body: Pick<OutboxRequest, 'kind'> & Partial<Pick<OutboxRequest, 'payload'>>,
  t: SnapshotTopic,
  now: number = Date.now() / 1000,
): SnapshotTopic | null {
  if (body.kind === 'seen') {
    if (!t.unseen && t.tone !== 'result') return null;
    const seenAt: unknown = (body.payload as Record<string, unknown> | undefined)?.seen_at;
    if (typeof seenAt === 'number' && Number.isFinite(seenAt) && seenAt > 0 && t.updated_at > seenAt) return null;
    return { ...t, unseen: false, ...(t.tone === 'result' ? { tone: 'done' } : {}) };
  }
  if (body.kind === 'dismiss') {
    if (typeof t.board !== 'string' || t.board === '') return null;
    return { ...t, board: '' };
  }
  if (body.kind === 'topic_pin') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (t.kind !== 'topic' || typeof p.pinned !== 'boolean') return null;
    const pinned: boolean = typeof t.pinned_at === 'number';
    if (p.pinned === pinned) return null;
    if (!p.pinned) {
      const rest: SnapshotTopic = { ...t };
      delete rest.pinned_at;
      return rest;
    }
    return { ...t, pinned_at: typeof p.at === 'number' && p.at > 0 ? p.at : now };
  }
  if (body.kind === 'topic_archive') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (t.kind !== 'topic' || typeof p.archived !== 'boolean') return null;
    const cur: boolean = !!t.archived;
    if (p.archived === cur) return null;
    if (!p.archived) {
      const rest: SnapshotTopic = { ...t };
      delete rest.archived;
      delete rest.archived_at;
      return rest;
    }
    return { ...t, archived: true, archived_at: now };
  }
  if (body.kind === 'end') {
    if (t.kind !== 'topic') return null;
    if (!t.board && t.tone === 'cancelled' && t.state === '已停止') return null;
    return { ...t, board: '', state: '已停止', tone: 'cancelled' };
  }
  if (body.kind === 'recover') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (p.action === 'stop_auto_retry') return null;
    if (!t.board && t.tone === 'running' && t.state === '在做') return null;
    return { ...t, board: '', state: '在做', tone: 'running' };
  }
  if (body.kind === 'stop') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (p.collab) return null;
    if (t.progress?.stopping) return null;
    const progJob: string = normalizeJobId(t.progress?.job_id);
    const targetJob: string = normalizeJobId(p.target_job_id);
    if (targetJob && progJob && progJob !== targetJob) return null;
    return {
      ...t,
      progress: {
        ...(t.progress ?? {}),
        ...(targetJob && !progJob ? { job_id: Number(targetJob) } : {}),
        stopping: true,
      },
    };
  }
  if (body.kind === 'answer') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (p.restore === true) return null;
    if (t.tone !== 'waiting' && t.state !== '等你') return null;
    const aside: boolean = p.aside === true;
    return { ...t, state: aside ? '空闲' : '在做', tone: aside ? 'done' : 'running' };
  }
  if (body.kind === 'say') {
    const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
    if (p.queue === true || p.room === true) return null;
    if (t.state === '在做' || t.tone === 'running') return null;
    return {
      ...t,
      board: '',
      state: '在做',
      tone: 'running',
      progress: {
        ...(t.progress ?? {}),
        stopping: false,
        live_stage: { code: 'submitted', since: now },
      },
    };
  }
  if (body.kind === 'stop_and_retry' || body.kind === 'stop_and_switch') {
    return {
      ...t,
      board: '',
      state: '在做',
      tone: 'running',
      progress: {
        ...(t.progress ?? {}),
        stopping: false,
        live_stage: { code: 'submitted', since: now },
      },
    };
  }
  return null;
}

export interface Optimistic {
  key: string;
  placed: SnapshotTopic | null;
  was: SnapshotTopic | null;
  removedQuestions?: QuestionView[];
}

export function applyOptimistic(
  snap: SnapshotResponse | undefined,
  body: Pick<OutboxRequest, 'kind' | 'topic_key'> & Partial<Pick<OutboxRequest, 'payload'>>,
): { snap: SnapshotResponse; mark: Optimistic } | null {
  if (!snap || !body.topic_key) return null;
  const i: number = snap.topics.findIndex((t: SnapshotTopic) => t.key === body.topic_key);
  const was: SnapshotTopic | null = i >= 0 ? snap.topics[i] : null;
  const placed: SnapshotTopic | null = was ? optimisticTopic(body, was) : null;

  let removedQuestions: QuestionView[] | undefined;
  let nextQuestions: QuestionView[] = snap.questions;
  const p: Record<string, unknown> = (body.payload ?? {}) as Record<string, unknown>;
  if (body.kind === 'answer' && p.restore !== true && typeof p.token === 'string' && p.token) {
    const token: string = p.token;
    const matched = snap.questions.filter((q: QuestionView) => q.token === token);
    if (matched.length) {
      removedQuestions = matched;
      nextQuestions = snap.questions.filter((q: QuestionView) => q.token !== token);
    }
  } else if (body.kind === 'end') {
    const matched = snap.questions.filter((q: QuestionView) => q.topic_key === body.topic_key);
    if (matched.length) {
      removedQuestions = matched;
      nextQuestions = snap.questions.filter((q: QuestionView) => q.topic_key !== body.topic_key);
    }
  }

  if (!placed && !removedQuestions) return null;
  const topics: SnapshotTopic[] = placed ? snap.topics.slice() : snap.topics;
  if (placed && i >= 0) topics[i] = placed;
  return {
    snap: { ...snap, topics, questions: nextQuestions },
    mark: { key: body.topic_key, placed, was, ...(removedQuestions ? { removedQuestions } : {}) },
  };
}

function sameLiveStage(
  a: SnapshotTopic['progress'] extends { live_stage?: infer S } ? S : unknown,
  b: SnapshotTopic['progress'] extends { live_stage?: infer S } ? S : unknown,
): boolean {
  if (a === b) return true;
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return false;
  const oa = a as { code?: unknown; since?: unknown };
  const ob = b as { code?: unknown; since?: unknown };
  return oa.code === ob.code && oa.since === ob.since;
}

function sameOptimisticTopic(cur: SnapshotTopic, placed: SnapshotTopic): boolean {
  if (cur === placed) return true;
  if (cur.key !== placed.key) return false;
  return cur.state === placed.state
    && cur.tone === placed.tone
    && cur.board === placed.board
    && cur.unseen === placed.unseen
    && cur.pinned_at === placed.pinned_at
    && cur.archived === placed.archived
    && cur.updated_at === placed.updated_at
    && cur.progress?.stopping === placed.progress?.stopping
    && cur.progress?.job_id === placed.progress?.job_id
    && sameLiveStage(cur.progress?.live_stage, placed.progress?.live_stage);
}

export function undoOptimistic(snap: SnapshotResponse | undefined, mark: Optimistic): SnapshotResponse | null {
  if (!snap) return null;
  let changed = false;
  let topics: SnapshotTopic[] = snap.topics;
  if (mark.placed && mark.was) {
    const placed: SnapshotTopic = mark.placed;
    const i: number = snap.topics.findIndex((t: SnapshotTopic) => sameOptimisticTopic(t, placed));
    if (i >= 0) {
      topics = snap.topics.slice();
      topics[i] = mark.was;
      changed = true;
    }
  }
  let questions: QuestionView[] = snap.questions;
  if (mark.removedQuestions?.length) {
    const existing = new Set<string>(snap.questions.map((q: QuestionView) => q.token));
    const restore = mark.removedQuestions.filter((q: QuestionView) => !existing.has(q.token));
    if (restore.length) {
      questions = [...restore, ...snap.questions];
      changed = true;
    }
  }
  return changed ? { ...snap, topics, questions } : null;
}

export const shouldUndo = (phase: TrackResult['phase'], gone: boolean): boolean => phase === 'failed' || (phase === 'timeout' && !gone);

export const answerAct = (o: Pick<OutboxView, 'payload'>): 'answer' | 'aside' | 'restore' =>
  o.payload?.restore === true ? 'restore' : o.payload?.aside === true ? 'aside' : 'answer';

export function priorAnswer(ops: ReadonlyArray<OutboxView>, token: string): OutboxView | null {
  let last: OutboxView | null = null;
  for (const o of ops) if (o.kind === 'answer' && o.payload?.token === token && (!last || o.seq > last.seq)) last = o;
  if (!last || answerAct(last) === 'restore' || (last.state !== 'new' && last.state !== 'done')) return null;
  return last;
}

export interface TrackDeps {
  now: () => number;
  sleep: (ms: number) => Promise<void>;
  status: (opId: string, waitSec: number) => Promise<{ state: string; message?: string; patched?: unknown }>;
  pull: (p: Pull) => Promise<void>;
  view: () => View;
}

export interface TrackResult {
  phase: 'done' | 'failed' | 'timeout';
  message: string;
  patched?: boolean;
  patchedItems?: { type: string; key: string }[];
}

export function patchedPulls(items: ReadonlyArray<{ type: string; key: string }>, topicKey?: string): Pull[] {
  const out = new Map<string, Pull>();
  const add = (p: Pull): void => {
    out.set(pullId(p), p);
  };
  for (const it of items) {
    if (it.type === 'settings') {
      const k: string = it.key;
      add(k === 'tidy' ? { t: 'tidy' } : k === 'upgrade' ? { t: 'upgrade' } : k === 'quota' || k === 'resource_quota' ? { t: 'quota' } : k === 'schedules' ? { t: 'schedules' }
        : k === 'memory' || k.startsWith('memory:') ? { t: 'memory' } : { t: 'settings' });
    } else if (it.type !== 'login') {
      add({ t: 'snapshot' });
      if ((it.type === 'topic' && it.key) || (it.type === 'turn' && topicKey)) add({ t: 'turns', key: it.type === 'topic' ? it.key : topicKey ?? '' });
    }
  }
  return [...out.values()];
}

const MEMORY_OP_KINDS: readonly string[] = ['memory_edit', 'memory_undo', 'forget', 'memory_fix'];
export const ANY_PROJECT = '*';

export function projectsTouched(body: Pick<OutboxRequest, 'kind' | 'project_key' | 'payload'>, items?: ReadonlyArray<{ type: string; key: string }>): string[] {
  const out = new Set<string>();
  const put = (k: unknown): void => {
    if (typeof k === 'string' && k) out.add(k);
  };
  put(body.project_key);
  const pl: Record<string, unknown> = body.payload ?? {};
  put(pl.project_key);
  if (Array.isArray(pl.ops)) for (const op of pl.ops as unknown[]) if (op && typeof op === 'object') put((op as { project_key?: unknown }).project_key);
  for (const it of items ?? []) if (it.type === 'project') put(it.key);
  if (!out.size && MEMORY_OP_KINDS.includes(body.kind)) out.add(ANY_PROJECT);
  return [...out];
}

/** POST /api/outbox 抛网络/超时/5xx 错时，按 op_id 做受限对账探测的退避间隔（毫秒） */
export const POST_RECONCILE_DELAYS_MS: readonly number[] = [0, 350, 800];

/** 从 axios / fetch 风格错误中提取 HTTP 状态码（网络层错误或无状态码返回 null） */
export function httpStatusOf(err: unknown): number | null {
  const e = err as { response?: { status?: unknown }; status?: unknown } | null | undefined;
  const raw: unknown = e?.response?.status ?? e?.status;
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
}

/** 明确属于客户端业务拒收（4xx 且非 408 超时）：服务端不会落库，无需按 op_id 对账 */
export function isDefiniteClientReject(err: unknown): boolean {
  const status: number | null = httpStatusOf(err);
  return status !== null && status >= 400 && status < 500 && status !== 408;
}

/** 解析单条发件箱状态响应：已落终态（done/failed）时返回 TrackResult（含 K5 patched），否则返回 null */
export function parseOutboxStatus(r: { state: string; message?: string; patched?: unknown } | null | undefined): TrackResult | null {
  if (!r || (r.state !== 'done' && r.state !== 'failed')) return null;
  const p = r.patched as { items?: unknown } | null | undefined;
  if (!p || typeof p !== 'object') return { phase: r.state, message: r.message ?? '' };
  const items = (Array.isArray(p.items) ? p.items : []).filter(
    (x: unknown): x is { type: string; key: string } =>
      !!x && typeof (x as { type?: unknown }).type === 'string' && typeof (x as { key?: unknown }).key === 'string',
  );
  return { phase: r.state, message: r.message ?? '', patched: true, patchedItems: items };
}

export interface ReconcilePostDeps {
  sleep: (ms: number) => Promise<void>;
  status: (opId: string) => Promise<OutboxStatus>;
}

/**
 * T503-2：POST /api/outbox 抛错后按同一 op_id 对账。
 * - 明确 4xx（非 408）业务拒收：直接返回 null（0 次探测）；
 * - 网络/超时/5xx/断连：按 delays 受限探测 GET /api/outbox/:opId；
 *   查到服务端已落库（new/done/failed）立刻返回；收到 404/4xx 确认未落库立刻停探返回 null。
 */
export async function reconcilePostError(
  d: ReconcilePostDeps,
  opId: string,
  postErr: unknown,
  o: { gone?: () => boolean; delays?: readonly number[] } = {},
): Promise<OutboxStatus | null> {
  if (isDefiniteClientReject(postErr)) return null;
  const delays: readonly number[] = o.delays ?? POST_RECONCILE_DELAYS_MS;
  for (const delay of delays) {
    if (o.gone?.()) return null;
    if (delay > 0) await d.sleep(delay);
    if (o.gone?.()) return null;
    try {
      const st: OutboxStatus = await d.status(opId);
      if (st && (st.state === 'new' || st.state === 'done' || st.state === 'failed')) {
        return st;
      }
      return null;
    } catch (probeErr) {
      if (isDefiniteClientReject(probeErr)) return null;
    }
  }
  return null;
}

export async function trackReceipt(
  d: Pick<TrackDeps, 'now' | 'sleep' | 'status'>,
  opId: string,
  o: { ms?: number; gone?: () => boolean; waitSec?: number; gap?: (i: number) => number } = {},
): Promise<TrackResult> {
  const ms: number = o.ms ?? OP_WAIT_MS;
  const gap: (i: number) => number = o.gap ?? pollGap;
  const t0: number = d.now();
  let started: number = t0;
  for (let i = 0; d.now() - t0 < ms; i += 1) {
    await d.sleep(Math.max(0, gap(i) - (d.now() - started)));
    if (o.gone?.()) break;
    started = d.now();
    try {
      const r = await d.status(opId, o.waitSec ?? SERVER_WAIT_S);
      const parsed: TrackResult | null = parseOutboxStatus(r);
      if (parsed) return parsed;
    } catch {
      /* 取不到就接着问 */
    }
  }
  return { phase: 'timeout', message: '' };
}

const pullAll = (d: Pick<TrackDeps, 'pull'>, ps: Pull[]): Promise<unknown> => Promise.all(ps.map((p: Pull) => d.pull(p).catch(() => undefined)));

export async function settle(
  d: Pick<TrackDeps, 'now' | 'sleep' | 'pull' | 'view'>,
  plan: { all: Pull[]; follow: Pull[]; done?: Pull[] },
  result: TrackResult,
  expect: Expect | null,
  ms: number = SETTLE_MS,
): Promise<boolean> {
  await pullAll(d, plan.all);
  if (result.patched && ms <= SETTLE_MS) return !expect || expect(d.view());
  if (result.phase !== 'done' || !plan.follow.length) return !expect || expect(d.view());
  if (expect && expect(d.view())) {
    // 第一次取齐就看到了：快照和轮次是同时取的，快照可能还是旧的（Neon 评审 #4），再补取一次 plan.done
    if (plan.done?.length) await pullAll(d, plan.done);
    return true;
  }
  const t0: number = d.now();
  for (let k = 0; d.now() - t0 < ms && (expect || k < SETTLE_BLIND); k += 1) {
    await d.sleep(SETTLE_GAP_MS);
    await pullAll(d, plan.follow);
    if (expect && expect(d.view())) {
      if (plan.done?.length) await pullAll(d, plan.done);
      return true;
    }
  }
  return !expect;
}
