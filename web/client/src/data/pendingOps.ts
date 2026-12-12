/**
 * 网页工作台统一的乐观意图与未确认发件薄层（按 op_id 索引）：
 * - 收拢全部 6 类元数据意图（已读、置顶、话题改名、话题归属、专项改名、专项头像）、
 *   7 类交互控制意图（停止、答题/暂不处理/撤销、不管了、改排队/撤排队、换配置、恢复重试、专项收尾/重开/停止）以及待确认发件（say/steer/queue）；
 * - 在视图读取前（useSnapshot / useTurns / 侧栏冻住快照）统一叠加，并兼容既有 topicSelectors；
 * - 等回执超时（timeout）不再静默回滚，转为 awaiting_confirm（展示“等 Covey 确认”），待服务端状态收敛或明确拒绝后干净回收；
 * - 未确认发件与关键操作持久化到浏览器 IndexedDB（按站点与登录身份隔离），刷新重开不丢，无痕或配额受限时平滑退回内存。
 */
import { clear as idbClear, createStore, del as idbDel, get as idbGet, keys as idbKeys, promisifyRequest, set as idbSet, type UseStore } from 'idb-keyval';
import {
  PROJECT_AVATARS,
  type OutboxKind,
  type OutboxRequest,
  type OutboxView,
  type ProjectAvatarName,
  type QuestionView,
  type QueuedJobView,
  type RoomResponse,
  type SayQuote,
  type SnapshotProject,
  type SnapshotResponse,
  type SnapshotTopic,
  type TurnAnswer,
  type TurnView,
  type TurnsResponse,
} from '@shared/api.interface';
import { OWNER_STOPPED_PROJECT, REOPENED_PROJECT, isRunningTurnStatus, reopenable, resolveProjectStatus } from '@shared/topicView';
import { browserStore } from '@client/src/lib/browserStore';
import { createSubscribers } from '@client/src/lib/subscribers';
import { SNAP_WHO, hash, siteOf } from './snapCache';
import { isPinned } from './topicPins';
import { makeSeenIntent, seenable, seenCovers, type SeenTopicLike } from './topicSeen';
import {
  ANSWER_RUNNING_HOLD_MS,
  DONE_HOLD_MS,
  PENDING_OP_TTL_MS,
  enterPhase,
  isFailedPhase,
  isOverlayPhase,
  isUnconfirmedPhase,
  mergeStoredOps,
  nextPhase,
  overlayFresh,
  overwriteSlot,
  retainOp,
  type OpEvent,
} from './opCore';

export { ANSWER_RUNNING_HOLD_MS, DONE_HOLD_MS, PENDING_OP_TTL_MS, isFailedPhase, isOverlayPhase, isUnconfirmedPhase };

export const PENDING_OPS_VERSION = 1;
const OPS_PREFIX = 'covey.ops.';
/** 被 Covey 拒收的发言气泡和删掉后留下的记号保留多久（7 天）：旧 Covey 写进历史的残留行一直在，记号过期太快它会重新冒出来；删掉的记号从删掉那一刻算 */
export const FAILED_KEEP_MS = 7 * 24 * 60 * 60 * 1000;
/**
 * 待发气泡（普通发话和答题）收到 done 回执后等你那一轮推回来的最长宽限期（毫秒），从回执办好那一刻（doneAt）起算。
 * 回执办好只说明 Covey 收下了，那一轮写进记录、推到网页还要一段：挂载盘慢的时候实测要 50 多秒。
 * 宽限期内那一轮一推回来就按 source_op 接棒收掉气泡，不会和它并排；等满还没来才兜底收掉。
 */
export const ECHO_GRACE_MS = 60_000;
/** 冷启动最多等待 IndexedDB 恢复的毫秒数，超时先画首屏、读到后补合并 */
const BOOT_WAIT_MS = 150;
/** 内存中保留的已完结/非持久跟踪条目上限 */
const KEEP_MEMORY_OPS = 120;
/** 持久化到 IndexedDB 的未确认条目上限 */
const MAX_PERSISTED_OPS = 100;
/** 认回显时容忍的跨机钟差（毫秒，供无 source_op 旧后端回退匹配） */
export const ECHO_SKEW_MS = 120_000;

const LIVE_TONES: ReadonlySet<string> = new Set(['running', 'stuck', 'queued']);
const CLOSED_PROJECT_STATUSES: ReadonlySet<string> = new Set(['做完', '收起', '已取消']);
const TARGET_JOB_RE = /^[1-9]\d{0,11}$/u;

export interface PendingFile {
  id?: string;
  name: string;
  mime: string;
  size?: number;
  src?: string;
  w?: number;
  h?: number;
}

/** 兼容既有 conv-store / ConvBits / QueuedBubbles 的待确认发件视图 */
export interface Pending {
  id: string;
  text: string;
  at: number;
  baseSeq: number;
  phase: 'sending' | 'sent' | 'failed';
  error?: string;
  delivery?: 'steer' | 'queue';
  targetTopicKey?: string;
  room?: boolean;
  targetRoom?: string;
  fromActivity?: boolean;
  to?: string[];
  integrator?: string;
  quote?: SayQuote;
  rawText?: string;
  files?: PendingFile[];
  reuseImages?: string[];
  awaitingConfirm?: boolean;
  /** phase 为 failed 时：true 是 Covey 收到后明确拒收（回执 failed），否则是请求没到网页服务 */
  rejected?: boolean;
  /** 失败气泡已被删掉：不再画，只留着把它在历史里的残留行一起藏起来，随 IndexedDB 保留到过期 */
  dismissed?: boolean;
  /** 答题/补充回答的即时气泡字段（仅提交回答/补充说明/交给你定携带） */
  kind?: 'say' | 'answer';
  doneAt?: number;
  answerToken?: string;
  answers?: TurnAnswer[];
  note?: string;
  answerPayload?: Record<string, unknown>;
  restoreDraft?: string;
}

export type PendingIntent =
  | {
      type: 'say';
      text: string;
      baseSeq: number;
      baseRound?: number;
      delivery?: 'steer' | 'queue';
      targetJobId?: string;
      room?: boolean;
      targetRoom?: string;
      fromActivity?: boolean;
      targetTopicKey?: string;
      to?: string[];
      integrator?: string;
      quote?: SayQuote;
      rawText?: string;
      files?: PendingFile[];
      reuseImages?: string[];
    }
  | { type: 'stop'; targetJobId?: string; room?: boolean }
  | {
      type: 'answer';
      token: string;
      act: 'answer' | 'aside' | 'restore';
      room?: boolean;
      text?: string;
      baseSeq?: number;
      answers?: TurnAnswer[];
      note?: string;
      files?: PendingFile[];
      reuseImages?: string[];
      answerPayload?: Record<string, unknown>;
      restoreDraft?: string;
    }
  | { type: 'dismiss' }
  | { type: 'queue_edit'; jobId: string; text: string; room?: boolean }
  | { type: 'queue_drop'; jobId: string; room?: boolean; recallText?: string }
  | { type: 'seen'; round: number; updatedAt: number; latestId: string; token: string; wasTone?: string }
  | { type: 'topic_pin'; pinned: boolean; at: number }
  | { type: 'topic_rename'; title: string }
  | { type: 'topic_move'; projectKey: string | null }
  | { type: 'project_rename'; title: string }
  | { type: 'project_avatar'; avatar: ProjectAvatarName }
  /** 换配置（switch）：回执前先在底部配置栏和快照里切到目标模型与参数，或挂待切换提示 */
  | {
      type: 'switch';
      model: string;
      effort: string;
      workMode: string;
      workspace?: string;
      runMode?: string;
      device?: string;
      modelName?: string;
      harness?: string;
      harnessTitle?: string;
      providerName?: string;
      /** 负责人运行中跨引擎延迟切或停止待停稳：仅乐观挂待切提示，不提前覆写现行运行模型 */
      pendingOnly?: { label: string; force: boolean; prevAt?: number };
    }
  /** 恢复重试（recover，不含 stop_auto_retry）：回执前先从停住切回在做 */
  | { type: 'recover'; action: string; jobId?: string }
  /** 重新打开专项、继续（reopen）：回执前先画成在做，只读底条、停住条马上换掉 */
  | { type: 'project_reopen' }
  /** 专项收尾（project_finish）：停住或收起的专项先摘掉停住条画成在做，由负责人总结收尾 */
  | { type: 'project_finish' }
  /** 停止专项（project_stop）：回执前先画成你停的停住 */
  | { type: 'project_stop' }
  | { type: 'other'; kind: string };

export type PendingOpKind = PendingIntent['type'];

/**
 * 一条操作的生命周期：
 * - sending: POST /api/outbox 仍在路上
 * - waiting: 已写入网页发件箱，等待 Covey 回执
 * - awaiting_confirm: 等待回执超时，不静默回滚，保持意图并温和展示“等 Covey 确认”
 * - done: Covey 回执办成，等待服务端快照/轮次收敛后回收
 * - failed: Covey 明确拒绝，停止叠加乐观态
 * - unsent: 请求未送达网页服务（网络/校验失败），停止叠加乐观态
 */
export type PendingOpPhase = 'sending' | 'waiting' | 'awaiting_confirm' | 'done' | 'failed' | 'unsent';

export interface PendingOp {
  opId: string;
  kind: PendingOpKind;
  outboxKind: OutboxKind;
  topicKey?: string;
  projectKey?: string;
  /** 发起该发件的视图 key（话题页为其 topicKey，大厅为管家或对话容器 key） */
  viewKey?: string;
  phase: PendingOpPhase;
  message: string;
  error?: string;
  createdAt: number;
  updatedAt: number;
  doneAt?: number;
  settled: boolean;
  intent: PendingIntent;
  /** 覆盖了同槽位更早的未决操作，收到回执或超时前不被旧快照提前回收 */
  superseded?: boolean;
  /** 仅标记是否为刷新后从 IndexedDB 恢复的条目 */
  restored?: boolean;
  /** 携带 recallText 的 queue_drop 确认 done 后已幂等回填到原话题草稿 */
  recallApplied?: boolean;
  /** 失败气泡被删掉后留下的记号：不再画气泡，但它在历史里的残留行照样藏着 */
  dismissed?: boolean;
}

const SNAPSHOT_KINDS: ReadonlySet<PendingOpKind> = new Set<PendingOpKind>([
  'say',
  'seen',
  'topic_pin',
  'topic_rename',
  'topic_move',
  'project_rename',
  'project_avatar',
  'project_reopen',
  'project_finish',
  'project_stop',
  'stop',
  'answer',
  'dismiss',
  'queue_edit',
  'queue_drop',
  'switch',
  'recover',
]);

const DURABLE_KINDS: ReadonlySet<PendingOpKind> = new Set<PendingOpKind>([
  'say',
  'stop',
  'answer',
  'dismiss',
  'queue_edit',
  'queue_drop',
  'switch',
  'recover',
  'seen',
  'topic_pin',
  'topic_rename',
  'topic_move',
  'project_rename',
  'project_avatar',
  'project_reopen',
  'project_finish',
  'project_stop',
]);

/** 专项自己的意图：按 projectKey 叠在快照的专项上 */
const PROJECT_KINDS: ReadonlySet<PendingOpKind> = new Set<PendingOpKind>([
  'project_rename',
  'project_avatar',
  'project_reopen',
  'project_finish',
  'project_stop',
]);

/** 该条 PendingOp 是否需要在对话区渲染即时待发答题气泡（仅提交回答/补充说明/交给你定；不处理和撤销不画气泡） */
export const isAnswerBubbleOp = (op: Pick<PendingOp, 'intent'>): boolean =>
  op.intent.type === 'answer'
  && op.intent.act === 'answer'
  && Boolean(
    (op.intent.answers && op.intent.answers.length > 0)
    || op.intent.note
    || op.intent.text
    || op.intent.files?.length
    || op.intent.reuseImages?.length,
  );

/** 发言或带即时气泡的答题：失败时要留成气泡等你处理 */
export const isBubbleKind = (op: Pick<PendingOp, 'kind' | 'intent'>): boolean => op.kind === 'say' || isAnswerBubbleOp(op);

/** 是否需要随 IndexedDB 跨刷新持久化：叠加态全部持久化；发言与答题气泡没发出去（unsent）或被 Covey 拒收（failed）的也留到刷新后重试或删掉 */
export const isDurableOp = (op: Pick<PendingOp, 'kind' | 'phase' | 'intent'>): boolean =>
  DURABLE_KINDS.has(op.kind)
  && (isOverlayPhase(op.phase) || (isBubbleKind(op) && isFailedPhase(op.phase)));

/** 这条记录过期了没有：拒收的气泡和删掉记号按 FAILED_KEEP_MS，其余按 PENDING_OP_TTL_MS */
export function opExpired(op: Pick<PendingOp, 'kind' | 'phase' | 'intent' | 'createdAt' | 'updatedAt' | 'dismissed'>, nowMs: number): boolean {
  if (op.phase === 'failed' && isBubbleKind(op)) return nowMs - (op.dismissed ? op.updatedAt : op.createdAt) >= FAILED_KEEP_MS;
  return nowMs - op.createdAt >= PENDING_OP_TTL_MS;
}

/** 网页发出的排队/补充消息对应的 message_id（与后端 PREFIX = "web-" 一致） */
export const pendingMessageId = (opId: string): string => `web-${opId}`;

/** 从服务端轮次提取它对应的网页发件 op_id：优先读结构化 source_op，其次兼容 web-<op_id> message_id 与大厅 ob-<op_id> key */
export function turnSourceOp(t: Pick<TurnView, 'key' | 'source_op' | 'message_id'>): string {
  const direct: string = typeof t.source_op === 'string' ? t.source_op.trim() : '';
  if (direct) return direct;
  const mid: string = typeof t.message_id === 'string' ? t.message_id.trim() : '';
  if (mid.startsWith('web-') && mid.length > 4) return mid.slice(4);
  const key: string = typeof t.key === 'string' ? t.key.trim() : '';
  if (key.startsWith('ob-') && key.length > 3) return key.slice(3);
  return '';
}

/** 失败发言在历史里的残留行（旧 Covey 先写历史再校验）：只按 op_id 精确认（source_op、web-<op_id> 的 message_id、大厅 ob-<op_id>），
 *  不用正文和时刻去猜，免得把别处（飞书、别的设备）发的同一句话画成未发送 */
export function findResidualTurn<T extends Pick<TurnView, 'key' | 'role' | 'source_op' | 'message_id'>>(
  p: Pick<Pending, 'id'>,
  turns: readonly T[],
): T | undefined {
  return turns.find((t: T) => t.role === 'owner' && turnSourceOp(t) === p.id);
}

const ANSWER_BODY_RE = /^\s*(?:用户补充回答：|用户对当前提问的反馈)/u;

/** 找到一条乐观发送消息（普通发言或答题提交）在 turns 里对应的回显轮次：优先按 op_id 精确对账，旧后端/历史轮次退回正文/答案 + seq + 钟差匹配 */
export function findEchoedTurn<
  T extends Pick<TurnView, 'key' | 'role' | 'seq' | 'body' | 'started_at' | 'source_op' | 'message_id' | 'answers' | 'note'>,
>(
  p: Pick<Pending, 'id' | 'text' | 'baseSeq' | 'at' | 'files' | 'reuseImages' | 'kind' | 'answers' | 'note'>,
  turns: readonly T[],
  room = false,
): T | undefined {
  const byOp: T | undefined = turns.find((t: T) => turnSourceOp(t) === p.id);
  if (byOp) return byOp;
  if (room) {
    const byRoomKey: T | undefined = turns.find((t: T) => t.key === `ob-${p.id}`);
    if (byRoomKey) return byRoomKey;
  }
  if (p.kind === 'answer') {
    const pNote: string = (p.note ?? '').trim();
    const pAnswers: readonly TurnAnswer[] = p.answers ?? [];
    return turns.find((t: T) => {
      if (t.role !== 'owner' || turnSourceOp(t)) return false;
      const newer: boolean = t.seq > p.baseSeq || (t.seq === p.baseSeq && (t.started_at ?? 0) * 1000 >= p.at - ECHO_SKEW_MS);
      if (!newer) return false;
      const isAnsTurn: boolean = Boolean(t.answers?.length) || ANSWER_BODY_RE.test(t.body || '');
      if (!isAnsTurn) return false;
      if (pNote) {
        const tNote: string = (t.note ?? '').trim();
        return tNote ? tNote === pNote : (t.body || '').includes(pNote);
      }
      if (pAnswers.length && t.answers?.length) {
        return t.answers.length === pAnswers.length && t.answers[0]?.choice === pAnswers[0]?.choice;
      }
      return true;
    });
  }
  const trimmed: string = p.text.trim();
  const hasMedia: boolean = Boolean(p.files?.length || p.reuseImages?.length);
  return turns.find(
    (t: T) =>
      t.role === 'owner'
      && !turnSourceOp(t)
      && (t.seq > p.baseSeq || (t.seq === p.baseSeq && (t.started_at ?? 0) * 1000 >= p.at - ECHO_SKEW_MS))
      && (hasMedia ? t.body.trim().startsWith(trimmed) : t.body.trim() === trimmed),
  );
}

/** 从轮次里找当前话题正在运行的任务号 */
function liveJobIdOf(turns: readonly Pick<TurnView, 'role' | 'status' | 'job_id' | 'topic_key'>[], topicKey: string): string {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const t = turns[i];
    if (t.role !== 'agent' || !isRunningTurnStatus(t)) continue;
    if (t.topic_key && t.topic_key !== topicKey) continue;
    const id: string = (t.job_id ?? '').trim();
    if (TARGET_JOB_RE.test(id)) return id;
  }
  return '';
}

const cleanTitle = (v: unknown): string =>
  typeof v === 'string' ? v.split(/\s+/u).filter(Boolean).join(' ') : '';

function parsePayloadFiles(raw: unknown): PendingFile[] {
  if (!Array.isArray(raw)) return [];
  const out: PendingFile[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const obj = item as Record<string, unknown>;
    const name: string = typeof obj.name === 'string' ? obj.name.trim() : '';
    const mime: string = typeof obj.mime === 'string' ? obj.mime.trim() : 'application/octet-stream';
    if (!name) continue;
    const id: string = typeof obj.id === 'string' ? obj.id.trim() : '';
    out.push({
      ...(id ? { id } : {}),
      name,
      mime,
      ...(typeof obj.size === 'number' && Number.isFinite(obj.size) ? { size: obj.size } : {}),
    });
  }
  return out;
}

function parseReuseImages(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0)
    .map((x: string) => x.trim().toLowerCase());
}

function answerMediaSummary(files: readonly PendingFile[], reuseImages: readonly string[]): string {
  let images = reuseImages.length;
  let docs = 0;
  for (const f of files) {
    if ((f.mime || '').startsWith('image/')) images += 1;
    else docs += 1;
  }
  const parts: string[] = [];
  if (images > 0) parts.push(`图片 ${images} 张`);
  if (docs > 0) parts.push(`文件 ${docs} 个`);
  return parts.length ? `附件：${parts.join('、')}` : '';
}

/** 根据提交载荷与题面构造即时待发回答气泡的预览数据（与后端 web_pairing.answer_rows 口径对齐） */
function buildAnswerBubbleFields(
  p: Record<string, unknown>,
  question: QuestionView | undefined,
  baseSeq: number,
  ctxFiles?: PendingFile[],
): {
  text: string;
  baseSeq: number;
  answers?: TurnAnswer[];
  note?: string;
  files?: PendingFile[];
  reuseImages?: string[];
  answerPayload: Record<string, unknown>;
  restoreDraft?: string;
} {
  const note: string = typeof p.note === 'string' ? p.note.trim() : '';
  const delegated: boolean = p.delegate === true;
  const skipAll: boolean = p.skip === true;
  const files: PendingFile[] = ctxFiles?.length ? ctxFiles : parsePayloadFiles(p.files);
  const reuseImages: string[] = parseReuseImages(p.reuse_images);
  const mediaSummary: string = answerMediaSummary(files, reuseImages);
  const rawAnswers: Record<string, unknown> =
    p.answers && typeof p.answers === 'object' && !Array.isArray(p.answers) ? (p.answers as Record<string, unknown>) : {};
  const answers: TurnAnswer[] = [];
  let restoreDraft: string = note;

  if (question?.questions?.length) {
    const singleFilesAnswer: boolean =
      question.questions.length === 1
      && !delegated
      && !skipAll
      && !note
      && Object.keys(rawAnswers).length === 0
      && Boolean(mediaSummary);
    for (const q of question.questions) {
      const prompt: string = (q.question || q.header || '').trim();
      let choice = '没答';
      if (delegated) {
        choice = '交给你定';
      } else if (singleFilesAnswer) {
        choice = mediaSummary;
      } else if (!skipAll) {
        const val: unknown = rawAnswers[q.id];
        if (val && typeof val === 'object' && !Array.isArray(val) && (val as { skip?: unknown }).skip === true) {
          choice = '没答';
        } else if (Array.isArray(val)) {
          const parts: string[] = val.map((x: unknown) => String(x ?? '').trim()).filter(Boolean);
          choice = parts.length ? parts.join('、') : '没答';
        } else if (typeof val === 'string' && val.trim()) {
          choice = val.trim();
        }
      }
      answers.push({ question: prompt, choice });
    }
    if (!restoreDraft && question.questions.length === 1 && !delegated && !skipAll) {
      const only = question.questions[0];
      const val: unknown = rawAnswers[only.id];
      if (typeof val === 'string' && val.trim()) {
        const typed: string = val.trim();
        const pickedOpt: boolean = only.options.some((o) => o.label === typed);
        if (!pickedOpt || only.options.length === 0) restoreDraft = typed;
      }
    }
  } else if (delegated) {
    answers.push({ question: '当前问题', choice: '交给你定' });
  } else {
    for (const [qid, val] of Object.entries(rawAnswers)) {
      let choice = '没答';
      if (!skipAll) {
        if (val && typeof val === 'object' && !Array.isArray(val) && (val as { skip?: unknown }).skip === true) {
          choice = '没答';
        } else if (Array.isArray(val)) {
          const parts: string[] = val.map((x: unknown) => String(x ?? '').trim()).filter(Boolean);
          choice = parts.length ? parts.join('、') : '没答';
        } else if (typeof val === 'string' && val.trim()) {
          choice = val.trim();
        }
      }
      answers.push({ question: qid, choice });
    }
    if (!restoreDraft && answers.length === 1 && answers[0].choice !== '没答') {
      restoreDraft = answers[0].choice;
    }
  }

  const text: string =
    note
    || restoreDraft
    || answers.map((a: TurnAnswer) => a.choice).filter((c: string) => c && c !== '没答').join('；')
    || mediaSummary
    || (delegated ? '交给你定' : '没答');

  return {
    text,
    baseSeq,
    ...(answers.length ? { answers } : {}),
    ...(note ? { note } : {}),
    ...(files.length ? { files } : {}),
    ...(reuseImages.length ? { reuseImages } : {}),
    answerPayload: { ...p },
    ...(restoreDraft ? { restoreDraft } : {}),
  };
}

/** 从一次发件请求推导对应的结构化意图载荷 */
export function buildIntentFromOutbox(
  body: OutboxRequest,
  ctx?: {
    topic?: SeenTopicLike;
    question?: QuestionView;
    includeAnswerBubble?: boolean;
    baseSeq?: number;
    files?: PendingFile[];
    nowMs?: number;
  },
): PendingIntent {
  const p: Record<string, unknown> = body.payload ?? {};
  const nowMs: number = ctx?.nowMs ?? Date.now();
  switch (body.kind) {
    case 'say': {
      const text: string = typeof p.text === 'string' ? p.text.trim() : '';
      const delivery: 'steer' | 'queue' | undefined = p.delivery === 'queue' ? 'queue' : p.delivery === 'steer' ? 'steer' : undefined;
      const targetJobId: string | undefined = typeof p.target_job_id === 'string' && p.target_job_id.trim() ? p.target_job_id.trim() : undefined;
      const reuseImages: string[] = Array.isArray(p.reuse_images)
        ? p.reuse_images.filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0).map((x: string) => x.trim().toLowerCase())
        : [];
      const to: string[] = Array.isArray(p.to)
        ? p.to.filter((x: unknown): x is string => typeof x === 'string' && x.trim().length > 0).map((x: string) => x.trim())
        : [];
      const integrator: string | undefined = typeof p.integrator === 'string' && p.integrator.trim() ? p.integrator.trim() : undefined;
      const rawQuote = p.quote && typeof p.quote === 'object' ? (p.quote as Record<string, unknown>) : null;
      const quoteTopic: string = rawQuote && typeof rawQuote.topic_key === 'string' ? rawQuote.topic_key.trim() : '';
      const quote: SayQuote | undefined = quoteTopic
        ? {
            topic_key: quoteTopic,
            ...(typeof rawQuote?.seq === 'number' && Number.isFinite(rawQuote.seq) && rawQuote.seq > 0 ? { seq: rawQuote.seq } : {}),
            ...(typeof rawQuote?.collab === 'string' && rawQuote.collab.trim() ? { collab: rawQuote.collab.trim() } : {}),
          }
        : undefined;
      const targetRoom: string | undefined = typeof p.target_room === 'string' && p.target_room.trim() ? p.target_room.trim() : undefined;
      const fromActivity: boolean = p.from_activity === true;
      const rawRound: unknown = ctx?.topic ? (ctx.topic as { round?: unknown }).round : undefined;
      const baseRound: number | undefined = typeof rawRound === 'number' && Number.isFinite(rawRound) ? rawRound : undefined;
      return {
        type: 'say',
        text,
        baseSeq: ctx?.baseSeq ?? 0,
        ...(baseRound !== undefined ? { baseRound } : {}),
        ...(delivery ? { delivery } : {}),
        ...(targetJobId ? { targetJobId } : {}),
        ...(p.room === true ? { room: true } : {}),
        ...(targetRoom ? { targetRoom } : {}),
        ...(fromActivity ? { fromActivity: true } : {}),
        ...(body.topic_key ? { targetTopicKey: body.topic_key } : {}),
        ...(to.length ? { to } : {}),
        ...(integrator ? { integrator } : {}),
        ...(quote ? { quote } : {}),
        ...(ctx?.files?.length ? { files: ctx.files } : {}),
        ...(reuseImages.length ? { reuseImages } : {}),
      };
    }
    case 'stop': {
      if (p.collab) return { type: 'other', kind: 'stop' };
      const jobId: string = typeof p.job_id === 'string' ? p.job_id.trim() : '';
      if (jobId) {
        return { type: 'queue_drop', jobId, ...(p.room === true ? { room: true } : {}) };
      }
      const targetJobId: string = typeof p.target_job_id === 'string' ? p.target_job_id.trim() : '';
      return {
        type: 'stop',
        ...(targetJobId ? { targetJobId } : {}),
        ...(p.room === true ? { room: true } : {}),
      };
    }
    case 'answer': {
      const token: string = typeof p.token === 'string' ? p.token.trim() : '';
      if (!token || p.hold_auto === true || p.stop_auto === true || p.override_auto === true) return { type: 'other', kind: 'answer' };
      const act: 'answer' | 'aside' | 'restore' = p.restore === true ? 'restore' : p.aside === true ? 'aside' : 'answer';
      const bubble = act === 'answer' && (ctx?.question || ctx?.includeAnswerBubble)
        ? buildAnswerBubbleFields(p, ctx?.question, ctx?.baseSeq ?? 0, ctx?.files)
        : null;
      return {
        type: 'answer',
        token,
        act,
        ...(p.room === true ? { room: true } : {}),
        ...(bubble ?? {}),
      };
    }
    case 'dismiss':
      return { type: 'dismiss' };
    case 'queue_edit': {
      const jobId: string = typeof p.job_id === 'string' ? p.job_id.trim() : '';
      if (!jobId || typeof p.text !== 'string') return { type: 'other', kind: 'queue_edit' };
      return { type: 'queue_edit', jobId, text: p.text.trim(), ...(p.room === true ? { room: true } : {}) };
    }
    case 'seen': {
      const seen = ctx?.topic ? makeSeenIntent(ctx.topic, nowMs) : null;
      if (!seen) return { type: 'other', kind: 'seen' };
      return {
        type: 'seen',
        round: seen.round,
        updatedAt: seen.updatedAt,
        latestId: seen.latestId,
        token: seen.token,
        ...(seen.wasTone ? { wasTone: seen.wasTone } : {}),
      };
    }
    case 'topic_pin': {
      if (typeof p.pinned !== 'boolean') return { type: 'other', kind: 'topic_pin' };
      const at: number = typeof p.at === 'number' && p.at > 0 ? p.at : nowMs / 1000;
      return { type: 'topic_pin', pinned: p.pinned, at };
    }
    case 'topic_rename':
      return { type: 'topic_rename', title: cleanTitle(p.title) };
    case 'topic_move': {
      const raw: unknown = p.project_key;
      return { type: 'topic_move', projectKey: typeof raw === 'string' && raw ? raw : null };
    }
    case 'project_rename': {
      const title: string = cleanTitle(p.title);
      return title ? { type: 'project_rename', title } : { type: 'other', kind: 'project_rename' };
    }
    case 'project_avatar': {
      const avatar: unknown = p.avatar;
      return typeof avatar === 'string' && (PROJECT_AVATARS as readonly string[]).includes(avatar)
        ? { type: 'project_avatar', avatar: avatar as ProjectAvatarName }
        : { type: 'other', kind: 'project_avatar' };
    }
    case 'switch': {
      const model: string = typeof p.model === 'string' ? p.model.trim() : '';
      if (!model || !body.topic_key) return { type: 'other', kind: 'switch' };
      const effort: string = typeof p.effort === 'string' ? p.effort.trim() : '';
      const workMode: string = typeof p.work_mode === 'string' ? p.work_mode.trim() : '';
      const workspace: string | undefined = typeof p.workspace === 'string' ? p.workspace.trim() : undefined;
      const runMode: string | undefined = typeof p.run_mode === 'string' ? p.run_mode.trim() : undefined;
      const device: string | undefined = typeof p.device === 'string' ? p.device.trim() : undefined;
      return {
        type: 'switch',
        model,
        effort,
        workMode,
        ...(workspace !== undefined ? { workspace } : {}),
        ...(runMode !== undefined ? { runMode } : {}),
        ...(device !== undefined ? { device } : {}),
      };
    }
    case 'recover': {
      const action: string = typeof p.action === 'string' ? p.action.trim() : '';
      if (!action || action === 'stop_auto_retry' || !body.topic_key) return { type: 'other', kind: 'recover' };
      const jobId: string | undefined = typeof p.job_id === 'string' && p.job_id.trim() ? p.job_id.trim() : undefined;
      return { type: 'recover', action, ...(jobId ? { jobId } : {}) };
    }
    case 'reopen':
      return body.project_key ? { type: 'project_reopen' } : { type: 'other', kind: 'reopen' };
    case 'project_finish':
      return body.project_key ? { type: 'project_finish' } : { type: 'other', kind: 'project_finish' };
    case 'project_stop':
      return body.project_key ? { type: 'project_stop' } : { type: 'other', kind: 'project_stop' };
    default:
      return { type: 'other', kind: body.kind };
  }
}

/** 从一条持久化恢复的 PendingOp 重建最小 OutboxRequest，用于刷新后继续跟踪回执与拉取数据 */
export function toOutboxRequest(op: PendingOp): OutboxRequest {
  const it: PendingIntent = op.intent;
  let payload: Record<string, unknown> = {};
  switch (it.type) {
    case 'say':
      payload = {
        text: it.text,
        ...(it.delivery ? { delivery: it.delivery } : {}),
        ...(it.targetJobId ? { target_job_id: it.targetJobId } : {}),
        ...(it.room ? { room: true } : {}),
        ...(it.targetRoom ? { target_room: it.targetRoom } : {}),
        ...(it.fromActivity ? { from_activity: true } : {}),
        ...(it.to?.length ? { to: [...it.to] } : {}),
        ...(it.integrator ? { integrator: it.integrator } : {}),
        ...(it.quote ? { quote: { ...it.quote } } : {}),
        ...(it.reuseImages?.length ? { reuse_images: it.reuseImages } : {}),
      };
      break;
    case 'stop':
      payload = {
        ...(it.targetJobId ? { target_job_id: it.targetJobId } : {}),
        ...(it.room ? { room: true } : {}),
      };
      break;
    case 'answer':
      payload = {
        ...(it.answerPayload ?? {}),
        token: it.token,
        ...(it.act === 'aside' ? { aside: true } : it.act === 'restore' ? { restore: true } : {}),
        ...(it.room ? { room: true } : {}),
      };
      break;
    case 'queue_edit':
      payload = { job_id: it.jobId, text: it.text, ...(it.room ? { room: true } : {}) };
      break;
    case 'queue_drop':
      payload = { job_id: it.jobId, ...(it.room ? { room: true } : {}) };
      break;
    case 'topic_pin':
      payload = { pinned: it.pinned, at: it.at };
      break;
    case 'topic_rename':
      payload = { title: it.title };
      break;
    case 'topic_move':
      payload = { project_key: it.projectKey };
      break;
    case 'project_rename':
      payload = { title: it.title };
      break;
    case 'project_avatar':
      payload = { avatar: it.avatar };
      break;
    case 'switch':
      payload = {
        model: it.model,
        effort: it.effort,
        work_mode: it.workMode,
        ...(it.workspace !== undefined ? { workspace: it.workspace } : {}),
        ...(it.runMode !== undefined ? { run_mode: it.runMode } : {}),
        ...(it.device !== undefined ? { device: it.device } : {}),
      };
      break;
    case 'recover':
      payload = { action: it.action, ...(it.jobId ? { job_id: it.jobId } : {}) };
      break;
    default:
      payload = {};
  }
  return {
    op_id: op.opId,
    kind: op.outboxKind,
    ...(op.topicKey ? { topic_key: op.topicKey } : {}),
    ...(op.projectKey ? { project_key: op.projectKey } : {}),
    payload,
  };
}

/* ---------- 视图叠加纯函数（在 topicSelectors 读取之前叠加，零副作用） ---------- */

function switchConfigMatched(
  cfg: SnapshotTopic['config'] | undefined,
  intent: Extract<PendingIntent, { type: 'switch' }>,
): boolean {
  if (!cfg) return false;
  if (cfg.model !== intent.model) return false;
  if (cfg.effort !== intent.effort) return false;
  if ((cfg.work_mode ?? '') !== intent.workMode) return false;
  if (intent.workspace !== undefined && (cfg.workspace ?? '') !== intent.workspace) return false;
  if (intent.runMode !== undefined && (cfg.run_mode ?? '') !== intent.runMode) return false;
  if (intent.device !== undefined && (cfg.device ?? '') !== intent.device) return false;
  return true;
}

function switchIntentConverged(
  cfg: SnapshotTopic['config'] | undefined,
  intent: Extract<PendingIntent, { type: 'switch' }>,
): boolean {
  if (switchConfigMatched(cfg, intent)) return true;
  const pending = intent.pendingOnly;
  if (!pending || !cfg?.pending_switch?.label) return false;
  if ((cfg.pending_switch.force !== false) !== pending.force) return false;
  return pending.prevAt === undefined || cfg.pending_switch.at !== pending.prevAt;
}

function applyTopicIntent<T extends SnapshotTopic>(topic: T, op: PendingOp): T {
  const intent: PendingIntent = op.intent;
  if (intent.type === 'seen') {
    if (!seenable(topic) || (!topic.unseen && topic.tone !== 'result')) return topic;
    if (!seenCovers(topic, { ...intent, t: op.createdAt })) return topic;
    // 负责人的有结果只看 unseen（shared/topicView.ts），它自己的 view 照旧留着
    if (topic.kind === 'lead') return { ...topic, unseen: false };
    const next: T = { ...topic, unseen: false, ...(topic.tone === 'result' ? { tone: 'done' } : {}) };
    delete (next as Partial<SnapshotTopic>).view;
    return next;
  }
  if (intent.type === 'topic_pin') {
    if (topic.kind !== 'topic' || isPinned(topic) === intent.pinned) return topic;
    if (intent.pinned) return { ...topic, pinned_at: intent.at };
    const next: T = { ...topic };
    delete (next as Partial<SnapshotTopic>).pinned_at;
    return next;
  }
  if (intent.type === 'topic_rename') {
    if (topic.kind !== 'topic' || !intent.title) return topic;
    if (topic.title === intent.title && topic.title_custom) return topic;
    return { ...topic, title: intent.title, title_custom: true };
  }
  if (intent.type === 'topic_move') {
    if (topic.kind !== 'topic' || topic.chat) return topic;
    if ((topic.project_key || null) === intent.projectKey) return topic;
    return { ...topic, project_key: intent.projectKey };
  }
  if (intent.type === 'dismiss') {
    if (typeof topic.board !== 'string' || topic.board === '') return topic;
    const next: T = { ...topic, board: '' };
    delete (next as Partial<SnapshotTopic>).view;
    return next;
  }
  if (intent.type === 'stop') {
    const tone: string = topic.view?.tone ?? topic.tone ?? '';
    if (topic.progress?.stopping || (!LIVE_TONES.has(tone) && topic.state !== '在做')) return topic;
    return { ...topic, progress: { ...(topic.progress ?? {}), stopping: true } };
  }
  if (intent.type === 'answer') {
    if (intent.act === 'restore') {
      const tone: string = topic.view?.tone ?? topic.tone ?? '';
      if (tone === 'waiting' && topic.state === '等你') return topic;
      const next: T = { ...topic, tone: 'waiting', state: '等你', board: topic.board || 'waiting' };
      delete (next as Partial<SnapshotTopic>).view;
      return next;
    }
    const tone: string = topic.view?.tone ?? topic.tone ?? '';
    if (tone !== 'waiting' && topic.state !== '等你') return topic;
    const nextTone: string = intent.act === 'aside' ? 'idle' : 'running';
    const nextState: string = intent.act === 'aside' ? '空闲' : '在做';
    const next: T = { ...topic, tone: nextTone, state: nextState };
    delete (next as Partial<SnapshotTopic>).view;
    return next;
  }
  if (intent.type === 'switch') {
    if (intent.pendingOnly) {
      if (switchIntentConverged(topic.config, intent)) return topic;
      const baseCfg = topic.config ?? { model: '', effort: '', work_mode: '', workspace: '', run_mode: '', device: '' };
      return {
        ...topic,
        config: {
          ...baseCfg,
          pending_switch: {
            label: intent.pendingOnly.label,
            force: intent.pendingOnly.force,
          },
        },
      };
    }
    if (switchConfigMatched(topic.config, intent) && !topic.config?.pending_switch && (!intent.modelName || topic.model_name === intent.modelName)) {
      return topic;
    }
    const colon: number = intent.model.indexOf(':');
    const nextHarness: string = intent.harness ?? (colon >= 0 ? intent.model.slice(0, colon) : topic.harness);
    const nextModel: string = colon >= 0 ? intent.model.slice(colon + 1) : intent.model;
    const modelMoved: boolean = intent.model !== (topic.config?.model ?? '');
    const nextConfig: NonNullable<SnapshotTopic['config']> = {
      ...(topic.config ?? { model: '', effort: '', work_mode: '', workspace: '', run_mode: '', device: '' }),
      model: intent.model,
      effort: intent.effort,
      work_mode: intent.workMode,
      ...(intent.workspace !== undefined ? { workspace: intent.workspace } : {}),
      ...(intent.runMode !== undefined ? { run_mode: intent.runMode } : {}),
      ...(intent.device !== undefined ? { device: intent.device } : {}),
    };
    delete nextConfig.pending_switch;
    const next: T = {
      ...topic,
      harness: nextHarness,
      model: nextModel,
      ...(intent.workspace !== undefined ? { workspace: intent.workspace } : {}),
      config: nextConfig,
    };
    if (intent.modelName) next.model_name = intent.modelName;
    else if (modelMoved) delete (next as Partial<SnapshotTopic>).model_name;
    if (intent.harnessTitle) next.harness_title = intent.harnessTitle;
    else if (nextHarness && nextHarness !== topic.harness) delete (next as Partial<SnapshotTopic>).harness_title;
    if (intent.providerName) next.provider_name = intent.providerName;
    else if (modelMoved) delete (next as Partial<SnapshotTopic>).provider_name;
    return next;
  }
  if (intent.type === 'recover') {
    const tone: string = topic.view?.tone ?? topic.tone ?? '';
    if (LIVE_TONES.has(tone) || topic.state === '在做') return topic;
    const next: T = { ...topic, tone: 'running', state: '在做', board: '' };
    delete (next as Partial<SnapshotTopic>).view;
    return next;
  }
  if (intent.type === 'say') {
    if (intent.room || intent.targetRoom) return topic;
    if (typeof intent.baseRound === 'number' && typeof topic.round === 'number' && topic.round > intent.baseRound) {
      return topic;
    }
    const tone: string = topic.view?.tone ?? topic.tone ?? '';
    if (LIVE_TONES.has(tone) || topic.state === '在做' || tone === 'waiting' || topic.state === '等你') return topic;
    const next: T = {
      ...topic,
      tone: 'running',
      state: '在做',
      unseen: false,
      ...(topic.board === 'stopped' || topic.board === 'result' ? { board: '' } : {}),
    };
    delete (next as Partial<SnapshotTopic>).view;
    return next;
  }
  if (intent.type === 'queue_edit') {
    if (!topic.queued_jobs?.some((q: QueuedJobView) => q.job_id === intent.jobId)) return topic;
    let changed = false;
    const nextJobs: QueuedJobView[] = topic.queued_jobs.map((q: QueuedJobView) => {
      if (q.job_id !== intent.jobId) return q;
      const out: QueuedJobView = { ...q };
      if (intent.text) {
        if (q.text === intent.text && !q.body_empty) return q;
        out.text = intent.text;
        delete out.body_empty;
        changed = true;
      } else if (q.attachments?.length) {
        const joined: string = q.attachments.join('；');
        if (q.body_empty && q.text === joined) return q;
        out.text = joined;
        out.body_empty = true;
        changed = true;
      }
      return out;
    });
    return changed ? { ...topic, queued_jobs: nextJobs } : topic;
  }
  if (intent.type === 'queue_drop') {
    if (!topic.queued_jobs?.some((q: QueuedJobView) => q.job_id === intent.jobId)) return topic;
    const nextJobs: QueuedJobView[] = topic.queued_jobs.filter((q: QueuedJobView) => q.job_id !== intent.jobId);
    const out: T = { ...topic };
    if (nextJobs.length) out.queued_jobs = nextJobs;
    else delete (out as Partial<SnapshotTopic>).queued_jobs;
    if (typeof out.queued_total === 'number' && out.queued_total > 0) {
      out.queued_total = Math.max(nextJobs.length, out.queued_total - 1);
    }
    return out;
  }
  return topic;
}

/** 补齐老快照中缺失的专项头像（避开活跃专项已占用的头像），确保无意图时结果也稳定 */
export function ensureProjectAvatars<T extends Pick<SnapshotProject, 'key' | 'avatar' | 'status'>>(
  list: readonly T[],
): readonly T[] {
  if (!list.some((p: T) => !p.avatar)) return list;
  const activeUsed = new Set<string>();
  for (const p of list) {
    if (p.avatar && !CLOSED_PROJECT_STATUSES.has(p.status)) activeUsed.add(p.avatar);
  }
  return list.map((p: T) => {
    if (p.avatar) return p;
    let h = 0;
    for (let i = 0; i < p.key.length; i += 1) h = (h * 31 + p.key.charCodeAt(i)) >>> 0;
    const start: number = h % PROJECT_AVATARS.length;
    let chosen: ProjectAvatarName = PROJECT_AVATARS[start];
    for (let step = 0; step < PROJECT_AVATARS.length; step += 1) {
      const cand: ProjectAvatarName = PROJECT_AVATARS[(start + step) % PROJECT_AVATARS.length];
      if (!activeUsed.has(cand)) {
        chosen = cand;
        break;
      }
    }
    if (!CLOSED_PROJECT_STATUSES.has(p.status)) activeUsed.add(chosen);
    return { ...p, avatar: chosen };
  });
}

/** 把全部生效中的乐观意图叠加到快照上（无改动时原样返回同一对象引用，避免击穿 memo） */
export function overlaySnapshot(
  snap: SnapshotResponse | undefined,
  opsList: readonly PendingOp[],
  nowMs: number = Date.now(),
): SnapshotResponse | undefined {
  if (!snap) return snap;
  const active: PendingOp[] = opsList
    .filter((op: PendingOp) => SNAPSHOT_KINDS.has(op.kind) && overlayFresh(op, nowMs))
    .sort((a: PendingOp, b: PendingOp) => a.createdAt - b.createdAt);

  if (!active.length) {
    const projects = ensureProjectAvatars(snap.projects) as SnapshotProject[];
    return projects === snap.projects ? snap : { ...snap, projects };
  }

  const byTopic = new Map<string, PendingOp[]>();
  const byProject = new Map<string, PendingOp[]>();
  const answeredTokens = new Set<string>();
  const reopenBySay = new Set<string>();

  for (const op of active) {
    if (op.intent.type === 'answer' && (op.intent.act === 'answer' || op.intent.act === 'aside')) {
      answeredTokens.add(op.intent.token);
    }
    if (op.topicKey) {
      const list: PendingOp[] = byTopic.get(op.topicKey) ?? [];
      list.push(op);
      byTopic.set(op.topicKey, list);
    }
    if (op.projectKey && PROJECT_KINDS.has(op.intent.type)) {
      const list: PendingOp[] = byProject.get(op.projectKey) ?? [];
      list.push(op);
      byProject.set(op.projectKey, list);
    }
  }

  let topicsChanged = false;
  const topics: SnapshotTopic[] = byTopic.size
    ? snap.topics.map((t: SnapshotTopic) => {
        const list: PendingOp[] | undefined = byTopic.get(t.key);
        if (!list) return t;
        let cur: SnapshotTopic = t;
        for (const op of list) {
          if (
            op.intent.type === 'say'
            && t.kind === 'lead'
            && t.project_key
            && !(typeof op.intent.baseRound === 'number' && typeof t.round === 'number' && t.round > op.intent.baseRound)
          ) {
            reopenBySay.add(t.project_key);
          }
          cur = applyTopicIntent(cur, op);
        }
        if (cur !== t) topicsChanged = true;
        return cur;
      })
    : snap.topics;

  let projectsChanged = false;
  let projects: SnapshotProject[] = byProject.size || reopenBySay.size
    ? snap.projects.map((p: SnapshotProject) => {
        const list: PendingOp[] | undefined = byProject.get(p.key);
        const sayReopen: boolean = reopenBySay.has(p.key);
        if (!list && !sayReopen) return p;
        let cur: SnapshotProject = p;
        if (sayReopen && reopenable(cur)) {
          cur = { ...cur, ...REOPENED_PROJECT };
        }
        for (const op of list ?? []) {
          if (op.intent.type === 'project_rename' && op.intent.title && cur.title !== op.intent.title) {
            cur = { ...cur, title: op.intent.title };
          } else if (op.intent.type === 'project_avatar' && cur.avatar !== op.intent.avatar) {
            cur = { ...cur, avatar: op.intent.avatar };
          } else if ((op.intent.type === 'project_reopen' || op.intent.type === 'project_finish') && reopenable(cur)) {
            cur = { ...cur, ...REOPENED_PROJECT };
          } else if (op.intent.type === 'project_stop' && resolveProjectStatus(cur).canStop) {
            cur = { ...cur, ...OWNER_STOPPED_PROJECT };
          }
        }
        if (cur !== p) projectsChanged = true;
        return cur;
      })
    : snap.projects;

  const filledProjects = ensureProjectAvatars(projects) as SnapshotProject[];
  if (filledProjects !== projects) {
    projects = filledProjects;
    projectsChanged = true;
  }

  let questions: QuestionView[] = snap.questions;
  let questionsChanged = false;
  if (answeredTokens.size && snap.questions.some((q: QuestionView) => answeredTokens.has(q.token))) {
    questions = snap.questions.filter((q: QuestionView) => !answeredTokens.has(q.token));
    questionsChanged = true;
  }

  if (!topicsChanged && !projectsChanged && !questionsChanged) return snap;
  return {
    ...snap,
    ...(topicsChanged ? { topics } : {}),
    ...(projectsChanged ? { projects } : {}),
    ...(questionsChanged ? { questions } : {}),
  };
}

/** 把该话题的生效意图叠加到轮次响应的 topic 头部（含 queue_edit / queue_drop / stop / seen / rename / pin / move / dismiss） */
export function overlayTurns<T extends TurnsResponse>(
  data: T | undefined,
  opsList: readonly PendingOp[],
  nowMs: number = Date.now(),
): T | undefined {
  if (!data?.topic) return data;
  const key: string = data.topic.key;
  const active: PendingOp[] = opsList
    .filter((op: PendingOp) => op.topicKey === key && SNAPSHOT_KINDS.has(op.kind) && overlayFresh(op, nowMs))
    .sort((a: PendingOp, b: PendingOp) => a.createdAt - b.createdAt);
  if (!active.length) return data;

  const runningNow: boolean = data.turns.some((t: TurnView) => isRunningTurnStatus(t));
  const liveJob: string = liveJobIdOf(data.turns, key);
  let nextTopic: T['topic'] = data.topic;
  let nextQuestion: QuestionView | null | undefined = data.question;
  for (const op of active) {
    // 停止意图只在目标任务仍在跑时叠加 progress.stopping，避免旧停止操作误标新任务
    if (op.intent.type === 'stop') {
      if (!runningNow) continue;
      if (op.intent.targetJobId && liveJob && op.intent.targetJobId !== liveJob) continue;
    }
    if (op.intent.type === 'say' && findEchoedTurn(opToPending(op), data.turns, !!op.intent.room)) {
      continue;
    }
    if (
      op.intent.type === 'answer'
      && op.intent.act === 'restore'
      && nextQuestion
      && nextQuestion.token === op.intent.token
      && nextQuestion.state !== 'open'
    ) {
      nextQuestion = { ...nextQuestion, state: 'open' };
    }
    nextTopic = applyTopicIntent(nextTopic, op);
  }
  if (nextTopic === data.topic && nextQuestion === data.question) return data;
  return {
    ...data,
    topic: nextTopic,
    ...(nextQuestion !== data.question ? { question: nextQuestion } : {}),
  };
}

/* ---------- 服务端原始数据收敛判断（只对照原始服务端响应，绝不对照已叠加视图） ---------- */

function isConvergedBySnapshot(op: PendingOp, snap: SnapshotResponse, nowMs: number): boolean {
  if (op.phase === 'sending') return false;
  if (op.superseded && op.phase === 'waiting') return false;
  const intent: PendingIntent = op.intent;
  if (intent.type === 'project_rename') {
    const p = snap.projects.find((x: SnapshotProject) => x.key === op.projectKey);
    return !p || p.title === intent.title;
  }
  if (intent.type === 'project_avatar') {
    const p = snap.projects.find((x: SnapshotProject) => x.key === op.projectKey);
    return !p || p.avatar === intent.avatar;
  }
  // 重开与收尾：Covey 推回的已经不是做完、收起、停住；停止：已经不是在做、等你（多半是你停的停住）
  if (intent.type === 'project_reopen' || intent.type === 'project_finish') {
    const p = snap.projects.find((x: SnapshotProject) => x.key === op.projectKey);
    return !p || !reopenable(p);
  }
  if (intent.type === 'project_stop') {
    const p = snap.projects.find((x: SnapshotProject) => x.key === op.projectKey);
    return !p || !resolveProjectStatus(p).canStop;
  }
  if (!op.topicKey) {
    if (intent.type === 'say' && intent.targetRoom) {
      return op.phase === 'done' && nowMs - (op.doneAt ?? op.updatedAt) > ECHO_GRACE_MS;
    }
    return false;
  }
  const t = snap.topics.find((x: SnapshotTopic) => x.key === op.topicKey);
  switch (intent.type) {
    case 'seen':
      return !t || (!t.unseen && t.tone !== 'result') || !seenCovers(t, { ...intent, t: op.createdAt });
    case 'topic_pin':
      return !t || isPinned(t) === intent.pinned;
    case 'topic_rename':
      if (!t) return true;
      return intent.title ? t.title === intent.title && !!t.title_custom : !t.title_custom;
    case 'topic_move':
      return !t || (t.project_key || null) === intent.projectKey;
    case 'dismiss':
      return !t || t.board === '';
    case 'stop': {
      if (!t) return true;
      const tone: string = t.view?.tone ?? t.tone ?? '';
      const hasOpenQ: boolean = snap.questions.some((q: QuestionView) => q.topic_key === op.topicKey && q.state === 'open');
      return !LIVE_TONES.has(tone) && t.state !== '在做' && !hasOpenQ;
    }
    case 'answer': {
      const open: boolean = snap.questions.some((q: QuestionView) => q.token === intent.token && q.state === 'open');
      if (intent.act === 'restore') return open;
      const tone: string = t ? (t.view?.tone ?? t.tone ?? '') : '';
      const stillWaiting: boolean = !!t && (tone === 'waiting' || t.state === '等你');
      const running: boolean = !!t && (LIVE_TONES.has(tone) || t.state === '在做');
      if (isAnswerBubbleOp(op)) {
        if (!open && running) return false;
        if (op.phase === 'done') return nowMs - (op.doneAt ?? op.updatedAt) > ECHO_GRACE_MS;
        return !open && !stillWaiting && nowMs - op.createdAt > ECHO_GRACE_MS;
      }
      return !open && !stillWaiting;
    }
    case 'queue_edit': {
      const hit = (t?.queued_jobs ?? []).find((q: QueuedJobView) => q.job_id === intent.jobId);
      if (!hit) return true;
      return intent.text ? hit.text.trim() === intent.text : hit.body_empty === true;
    }
    case 'queue_drop':
      // 携带撤回原文的 queue_drop 须等回执确认 done 并把原文写进草稿后再回收，避免刷新或离页期间提前清掉丢字
      if (intent.recallText && !op.recallApplied) return false;
      return !(t?.queued_jobs ?? []).some((q: QueuedJobView) => q.job_id === intent.jobId);
    case 'switch':
      return !t || switchIntentConverged(t.config, intent);
    case 'recover': {
      if (!t) return true;
      const tone: string = t.view?.tone ?? t.tone ?? '';
      return LIVE_TONES.has(tone) || t.state === '在做';
    }
    case 'say': {
      const mid: string = pendingMessageId(op.opId);
      if ((t?.queued_jobs ?? []).some((q: QueuedJobView) => q.message_id === mid)) return true;
      return op.phase === 'done' && nowMs - (op.doneAt ?? op.updatedAt) > ECHO_GRACE_MS;
    }
    default:
      return false;
  }
}

/** 大厅、负责人房间里的待发气泡等到了没有：那一轮推回来了，或回执办好（本页跟到的、发件箱那一行）以后过了宽限期 */
function isEchoedInRoom(op: PendingOp, data: RoomResponse, nowMs: number): boolean {
  if (findEchoedTurn(opToPending(op), data.turns, true)) return true;
  const row: OutboxView | undefined = (data.outbox ?? []).find((o: OutboxView) => o.op_id === op.opId);
  return (op.phase === 'done' || row?.state === 'done') && nowMs - (op.doneAt ?? op.updatedAt) > ECHO_GRACE_MS;
}

function isConvergedByTurns(op: PendingOp, data: TurnsResponse, nowMs: number): boolean {
  const intent: PendingIntent = op.intent;
  if (intent.type === 'say') {
    const p: Pending = opToPending(op);
    if (findEchoedTurn(p, data.turns, !!intent.room)) return true;
    const mid: string = pendingMessageId(op.opId);
    if ((data.topic.queued_jobs ?? []).some((q: QueuedJobView) => q.message_id === mid)) return true;
    // 回执办好（这一页跟到的，或发件箱里那一行）以后等宽限期：慢同步时你那一轮要回执后几十秒才推来
    const row: OutboxView | undefined = data.outbox.find((o: OutboxView) => o.op_id === op.opId);
    return (op.phase === 'done' || row?.state === 'done') && nowMs - (op.doneAt ?? op.updatedAt) > ECHO_GRACE_MS;
  }
  if (op.phase === 'sending') return false;
  if (op.superseded && op.phase === 'waiting') return false;
  switch (intent.type) {
    case 'stop': {
      const liveTurns = data.turns.filter((t: TurnView) => isRunningTurnStatus(t));
      const ended: boolean = intent.targetJobId
        ? !liveTurns.some((x: TurnView) => x.job_id === intent.targetJobId) && (liveTurns.length > 0 || data.topic.state !== '在做')
        : liveTurns.length === 0 && data.topic.state !== '在做';
      return ended && data.question?.state !== 'open';
    }
    case 'answer': {
      const open: boolean = !!data.question && data.question.token === intent.token && data.question.state === 'open';
      if (intent.act === 'restore') return open;
      if (!isAnswerBubbleOp(op)) return !open;
      if (open) return false;
      const p: Pending = opToPending(op);
      if (findEchoedTurn(p, data.turns, !!intent.room) || hasSiblingAnswerEcho(op, p, data.turns)) return true;
      const tone: string = data.topic.view?.tone ?? data.topic.tone ?? '';
      const running: boolean = LIVE_TONES.has(tone) || data.topic.state === '在做' || data.turns.some((t: TurnView) => isRunningTurnStatus(t));
      if (running) return false;
      const row: OutboxView | undefined = data.outbox.find((o: OutboxView) => o.op_id === op.opId);
      return (op.phase === 'done' || row?.state === 'done') && nowMs - (op.doneAt ?? op.updatedAt) > ECHO_GRACE_MS;
    }
    case 'queue_edit': {
      const hit = (data.topic.queued_jobs ?? []).find((q: QueuedJobView) => q.job_id === intent.jobId);
      if (!hit) return true;
      return intent.text ? hit.text.trim() === intent.text : hit.body_empty === true;
    }
    case 'queue_drop':
      if (intent.recallText && !op.recallApplied) return false;
      return !(data.topic.queued_jobs ?? []).some((q: QueuedJobView) => q.job_id === intent.jobId);
    case 'switch':
      return switchIntentConverged(data.topic.config, intent);
    case 'recover': {
      const tone: string = data.topic.view?.tone ?? data.topic.tone ?? '';
      return LIVE_TONES.has(tone) || data.topic.state === '在做' || data.turns.some((t: TurnView) => isRunningTurnStatus(t));
    }
    case 'seen':
      return (!data.topic.unseen && data.topic.tone !== 'result') || !seenCovers(data.topic, { ...intent, t: op.createdAt });
    case 'dismiss':
      return data.topic.board === '';
    default:
      return false;
  }
}

/** 另一窗口已对同一道题提交并落盘为正式回答轮次（仅在本条已 done 且具备有效 baseSeq 时生效，避免等待中被误收丢失失败草稿或被历史同题面误收） */
function hasSiblingAnswerEcho(op: Pick<PendingOp, 'phase'>, p: Pending, turns: readonly TurnView[]): boolean {
  if (op.phase !== 'done' || p.kind !== 'answer' || p.baseSeq <= 0 || !p.answers?.length) return false;
  const firstQ: string = p.answers[0]?.question?.trim() ?? '';
  if (!firstQ) return false;
  return turns.some((t: TurnView) =>
    t.role === 'owner'
    && t.seq > p.baseSeq
    && Boolean(t.source_op)
    && t.source_op !== p.id
    && Array.isArray(t.answers)
    && t.answers.some((a) => a.question.trim() === firstQ),
  );
}

/** 题已关、话题仍在做且回答轮次尚未推回时，答题气泡的 done 保留上限放宽至 ANSWER_RUNNING_HOLD_MS（统一经 retainOp 判定） */
function isAnswerBubbleExtendedHold(
  op: PendingOp,
  opts: { open: boolean; running: boolean; echoed: boolean },
): boolean {
  return isAnswerBubbleOp(op) && !isFailedPhase(op.phase) && !opts.open && opts.running && !opts.echoed;
}

/** 待发气泡（普通发话、答题）收到 done 回执但还没等到你那一轮时，是否已过宽限期：普通按 ECHO_GRACE_MS，答题运行中按 ANSWER_RUNNING_HOLD_MS */
export function shouldDropPendingBubble(
  p: Pick<Pending, 'at' | 'doneAt' | 'kind'>,
  rowState: OutboxView['state'] | undefined,
  nowMs: number = Date.now(),
  opts?: { keepWhileRunning?: boolean },
): boolean {
  if (rowState !== 'done') return false;
  const base: number = typeof p.doneAt === 'number' && Number.isFinite(p.doneAt) ? p.doneAt : p.at;
  const limit: number = p.kind === 'answer' && opts?.keepWhileRunning ? ANSWER_RUNNING_HOLD_MS : ECHO_GRACE_MS;
  return nowMs - base > limit;
}

/** 将一条 say 或带即时气泡的 answer PendingOp 投影为既有 Pending 气泡结构 */
export function opToPending(op: PendingOp): Pending {
  const phase: Pending['phase'] = op.phase === 'unsent' || op.phase === 'failed'
    ? 'failed'
    : op.phase === 'sending'
      ? 'sending'
      : 'sent';
  const errorPart = op.error ? { error: op.error } : op.phase === 'failed' && op.message ? { error: op.message } : {};
  const doneAtPart = typeof op.doneAt === 'number' && Number.isFinite(op.doneAt) ? { doneAt: op.doneAt } : {};
  const failPart = op.phase === 'failed' ? { rejected: true, ...(op.dismissed ? { dismissed: true } : {}) } : {};
  if (op.intent.type === 'answer') {
    const it = op.intent;
    return {
      id: op.opId,
      kind: 'answer',
      text: it.text ?? it.note ?? '',
      at: op.createdAt,
      ...doneAtPart,
      baseSeq: it.baseSeq ?? 0,
      phase,
      ...errorPart,
      ...failPart,
      ...(op.topicKey ? { targetTopicKey: op.topicKey } : {}),
      ...(it.room !== undefined ? { room: it.room } : {}),
      answerToken: it.token,
      ...(it.answers?.length ? { answers: it.answers } : {}),
      ...(it.note ? { note: it.note } : {}),
      ...(it.files?.length ? { files: it.files } : {}),
      ...(it.reuseImages?.length ? { reuseImages: it.reuseImages } : {}),
      ...(it.answerPayload ? { answerPayload: it.answerPayload } : {}),
      ...(it.restoreDraft ? { restoreDraft: it.restoreDraft } : {}),
      ...(op.phase === 'awaiting_confirm' ? { awaitingConfirm: true } : {}),
    };
  }
  const intent = op.intent.type === 'say' ? op.intent : null;
  return {
    id: op.opId,
    kind: 'say',
    text: intent?.text ?? '',
    at: op.createdAt,
    ...doneAtPart,
    baseSeq: intent?.baseSeq ?? 0,
    phase,
    ...errorPart,
    ...failPart,
    ...(intent?.delivery ? { delivery: intent.delivery } : {}),
    ...(intent?.targetTopicKey || op.topicKey ? { targetTopicKey: intent?.targetTopicKey || op.topicKey } : {}),
    ...(intent?.room !== undefined ? { room: intent.room } : {}),
    ...(intent?.targetRoom ? { targetRoom: intent.targetRoom } : {}),
    ...(intent?.fromActivity ? { fromActivity: true } : {}),
    ...(intent?.to?.length ? { to: intent.to } : {}),
    ...(intent?.integrator ? { integrator: intent.integrator } : {}),
    ...(intent?.quote ? { quote: intent.quote } : {}),
    ...(intent?.rawText ? { rawText: intent.rawText } : {}),
    ...(intent?.files?.length ? { files: intent.files } : {}),
    ...(intent?.reuseImages?.length ? { reuseImages: intent.reuseImages } : {}),
    ...(op.phase === 'awaiting_confirm' ? { awaitingConfirm: true } : {}),
  };
}

/* ---------- IndexedDB 持久化适配器（支持无痕/配额降级与单测注入） ---------- */

export interface PendingOpsStorage {
  get: (key: string) => Promise<unknown>;
  set: (key: string, val: unknown) => Promise<void>;
  del: (key: string) => Promise<void>;
  keys: () => Promise<unknown[]>;
  clear: () => Promise<void>;
  /** 可选单事务原子读改写：updater 返回 undefined 时在同一事务里删除 key */
  update?: (key: string, updater: (prev: unknown) => unknown) => Promise<void>;
}

interface PersistedEnvelope {
  v: number;
  site: string;
  who: string;
  savedAt: number;
  ops: PendingOp[];
}

const opsStorageKey = (site: string, who: string): string => `${OPS_PREFIX}${hash(`${site}\u0000${who}`)}`;

let defaultIdb: UseStore | null | undefined;
function getDefaultStorage(): PendingOpsStorage | null {
  if (defaultIdb === undefined) {
    try {
      defaultIdb = typeof indexedDB === 'undefined' ? null : createStore('covey-pending-ops', 'kv');
    } catch {
      defaultIdb = null;
    }
  }
  const st: UseStore | null = defaultIdb;
  if (!st) return null;
  return {
    get: (k: string) => idbGet(k, st),
    set: (k: string, v: unknown) => idbSet(k, v, st),
    del: (k: string) => idbDel(k, st),
    keys: () => idbKeys(st),
    clear: () => idbClear(st),
    update: (k: string, updater: (prev: unknown) => unknown) =>
      st('readwrite', (store: IDBObjectStore) =>
        new Promise<void>((resolve, reject) => {
          const req: IDBRequest<unknown> = store.get(k);
          req.onsuccess = () => {
            try {
              const next: unknown = updater(req.result);
              if (next === undefined) store.delete(k);
              else store.put(next, k);
              resolve(promisifyRequest(store.transaction));
            } catch (err) {
              reject(err);
            }
          };
          req.onerror = () => reject(req.error);
        }),
      ),
  };
}

/** 序列化单条待持久化操作：剔除仅本次会话有效的 blob: 图片地址 */
function serializeForIdb(op: PendingOp): PendingOp {
  if ((op.intent.type === 'say' || op.intent.type === 'answer') && op.intent.files?.length) {
    const cleanFiles: PendingFile[] = op.intent.files.map((f: PendingFile) => ({
      ...(f.id ? { id: f.id } : {}),
      name: f.name,
      mime: f.mime,
      ...(typeof f.size === 'number' ? { size: f.size } : {}),
      ...(typeof f.w === 'number' ? { w: f.w } : {}),
      ...(typeof f.h === 'number' ? { h: f.h } : {}),
    }));
    return { ...op, intent: { ...op.intent, files: cleanFiles } };
  }
  return op;
}

/** 校验从 IndexedDB 读回来的载荷：版本、站点、身份不符或已过期的一律丢弃 */
export function parsePersistedOps(raw: unknown, site: string, who: string, nowMs: number): PendingOp[] {
  const env = raw as Partial<PersistedEnvelope> | null;
  if (!env || typeof env !== 'object' || env.v !== PENDING_OPS_VERSION || env.site !== site || env.who !== who) {
    return [];
  }
  if (!Array.isArray(env.ops)) return [];
  const out: PendingOp[] = [];
  for (const item of env.ops) {
    if (!item || typeof item !== 'object') continue;
    const op = item as Partial<PendingOp>;
    if (typeof op.opId !== 'string' || !op.opId || typeof op.kind !== 'string' || !DURABLE_KINDS.has(op.kind as PendingOpKind)) continue;
    if (typeof op.outboxKind !== 'string' || !op.intent || typeof op.intent !== 'object') continue;
    if (typeof op.createdAt !== 'number' || !Number.isFinite(op.createdAt)) continue;
    const isBubble: boolean = op.kind === 'say' || isAnswerBubbleOp({ intent: op.intent as PendingIntent });
    const updatedAt: number = typeof op.updatedAt === 'number' && Number.isFinite(op.updatedAt) ? op.updatedAt : op.createdAt;
    if (op.createdAt > nowMs + 60_000) continue;
    if (opExpired({ kind: op.kind as PendingOpKind, phase: op.phase as PendingOpPhase, intent: op.intent as PendingIntent, createdAt: op.createdAt, updatedAt, dismissed: op.dismissed }, nowMs)) continue;
    const phase: PendingOpPhase = op.phase === 'sending' || op.phase === 'waiting' || op.phase === 'awaiting_confirm' || op.phase === 'done'
      || (isBubble && (op.phase === 'unsent' || op.phase === 'failed'))
      ? op.phase
      : 'waiting';
    const doneLimit: number = isAnswerBubbleOp({ intent: op.intent as PendingIntent }) ? ANSWER_RUNNING_HOLD_MS : DONE_HOLD_MS;
    if (phase === 'done' && nowMs - (op.doneAt ?? op.updatedAt ?? op.createdAt) >= doneLimit) continue;
    out.push({
      opId: op.opId,
      kind: op.kind as PendingOpKind,
      outboxKind: op.outboxKind as OutboxKind,
      ...(typeof op.topicKey === 'string' && op.topicKey ? { topicKey: op.topicKey } : {}),
      ...(typeof op.projectKey === 'string' && op.projectKey ? { projectKey: op.projectKey } : {}),
      ...(typeof op.viewKey === 'string' && op.viewKey ? { viewKey: op.viewKey } : {}),
      phase,
      message: typeof op.message === 'string' ? op.message : '',
      ...(typeof op.error === 'string' && op.error ? { error: op.error } : {}),
      createdAt: op.createdAt,
      updatedAt,
      ...(typeof op.doneAt === 'number' ? { doneAt: op.doneAt } : {}),
      settled: Boolean(op.settled),
      intent: op.intent as PendingIntent,
      restored: true,
      ...(op.recallApplied ? { recallApplied: true } : {}),
      ...(op.dismissed && isBubble && phase === 'failed' ? { dismissed: true } : {}),
    });
  }
  return out.slice(-MAX_PERSISTED_OPS);
}

/* ---------- 可实例化的单一薄仓（生产用默认全局实例，单测可独立建实例验证刷新/多账号/降级） ---------- */

const EMPTY_PENDING: Pending[] = [];
const EMPTY_OPS: PendingOp[] = [];

/** 失败气泡列表的签名：只在增删、删掉或原因变了时换引用，避免每次发送都让整段对话重画 */
const failedSig = (list: readonly Pending[]): string =>
  list.map((p: Pending) => `${p.id}\u0001${p.rejected ? 1 : 0}${p.dismissed ? 1 : 0}\u0001${p.error ?? ''}`).join('\u0002');

export interface PendingOpsStore {
  get: (opId: string) => PendingOp | undefined;
  all: () => readonly PendingOp[];
  snapshotOps: () => readonly PendingOp[];
  topicOps: (key: string) => readonly PendingOp[];
  topicOverlayOps: (key: string) => readonly PendingOp[];
  pendingSayOf: (viewKey: string) => readonly Pending[];
  /** 所有失败的发言与答题气泡（含已删掉的记号），对话区据此把历史里对应的残留行画成未发送或藏起来；内容不变时引用不变 */
  failedSays: () => readonly Pending[];
  activeStopOf: (topicKey: string) => PendingOp | undefined;
  activeAnswerOf: (topicKey: string, token: string) => PendingOp | undefined;
  activeQueueDropsOf: (topicKey: string) => readonly PendingOp[];
  activeQueueEditsOf: (topicKey: string) => readonly PendingOp[];
  unconfirmedDurable: () => PendingOp[];
  upsert: (op: PendingOp) => void;
  /** 改阶段以外的字段（settled、dismissed、意图）；阶段只走 apply */
  patch: (opId: string, patch: Partial<PendingOp>) => PendingOp | undefined;
  /** 收到一条会改阶段的消息（回执、发件箱那一行、POST 成败、超时）：按 opCore.nextPhase 改，阶段没变就原样返回；没有这条返回 undefined */
  apply: (opId: string, ev: OpEvent, info?: { message?: string }) => PendingOp | undefined;
  migrate: (oldOpId: string, newOpId: string) => PendingOp | undefined;
  remove: (opId: string) => boolean;
  removeMany: (opIds: readonly string[]) => number;
  reconcileSnapshot: (snap: SnapshotResponse, nowMs?: number) => string[];
  reconcileTurns: (topicKey: string, data: TurnsResponse, nowMs?: number) => { removed: string[]; failed: PendingOp[] };
  reconcileRoom: (data: RoomResponse, viewKeys?: readonly string[], nowMs?: number) => { removed: string[]; failed: PendingOp[] };
  subscribeAll: (cb: () => void) => () => void;
  subscribeSnapshot: (cb: () => void) => () => void;
  subscribeTopic: (key: string, cb: () => void) => () => void;
  subscribeTopicOverlay: (key: string, cb: () => void) => () => void;
  subscribePendingSay: (viewKey: string, cb: () => void) => () => void;
  subscribeOp: (opId: string, cb: () => void) => () => void;
  setScope: (site: string, who: string) => Promise<void>;
  prime: (site: string, who: string, waitMs?: number) => Promise<number>;
  flush: () => Promise<boolean>;
  clearStored: () => Promise<void>;
  clearMemory: () => void;
  isMemoryFallback: () => boolean;
}

export function createPendingOpsStore(opts: {
  storage?: () => PendingOpsStorage | null;
  now?: () => number;
} = {}): PendingOpsStore {
  const getStorage = opts.storage ?? getDefaultStorage;
  const nowFn = opts.now ?? Date.now;

  const map = new Map<string, PendingOp>();
  /** 本标签页显式收敛、删除或替换掉的 opId，用于在多标签页读改写合并时不把本地已清掉的条目复活 */
  const localRemoved = new Map<string, number>();
  const allSubs = createSubscribers();
  const snapSubs = createSubscribers();
  const topicSubs = new Map<string, ReturnType<typeof createSubscribers>>();
  const overlayTopicSubs = new Map<string, ReturnType<typeof createSubscribers>>();
  const saySubs = new Map<string, ReturnType<typeof createSubscribers>>();
  const opSubs = new Map<string, ReturnType<typeof createSubscribers>>();

  // 缓存只读数组引用，确保 useSyncExternalStore 快照引用稳定
  let allCache: readonly PendingOp[] = EMPTY_OPS;
  let snapCache: readonly PendingOp[] = EMPTY_OPS;
  let failedCache: readonly Pending[] = EMPTY_PENDING;
  let failedCacheSig = '';
  const topicOpsCache = new Map<string, readonly PendingOp[]>();
  const topicOverlayCache = new Map<string, readonly PendingOp[]>();
  const pendingSayCache = new Map<string, readonly Pending[]>();

  let scopeSite = '';
  let scopeWho = '';
  let memoryFallback = false;
  let flushScheduled = false;
  let flushPromise: Promise<boolean> = Promise.resolve(true);
  let primed = false;

  const rebuildAll = (): void => {
    allCache = map.size ? [...map.values()] : EMPTY_OPS;
    const failed: Pending[] = [];
    for (const op of map.values()) {
      if (isBubbleKind(op) && isFailedPhase(op.phase)) failed.push(opToPending(op));
    }
    const sig: string = failedSig(failed);
    if (sig !== failedCacheSig) {
      failedCacheSig = sig;
      failedCache = failed.length ? failed : EMPTY_PENDING;
    }
  };
  const rebuildSnap = (): void => {
    const list: PendingOp[] = [];
    for (const op of map.values()) {
      if (SNAPSHOT_KINDS.has(op.kind) && isOverlayPhase(op.phase)) list.push(op);
    }
    snapCache = list.length ? list : EMPTY_OPS;
  };
  const isBubbleOp = (op: PendingOp | undefined): boolean => Boolean(op && (op.kind === 'say' || isAnswerBubbleOp(op)));

  const rebuildTopic = (key: string): void => {
    const opsFor: PendingOp[] = [];
    const overlayFor: PendingOp[] = [];
    const sayFor: Pending[] = [];
    for (const op of map.values()) {
      if (op.topicKey === key || op.viewKey === key) opsFor.push(op);
      if (op.topicKey === key && SNAPSHOT_KINDS.has(op.kind)) overlayFor.push(op);
      if (isBubbleOp(op) && !op.dismissed && (op.viewKey === key || (!op.viewKey && op.topicKey === key))) {
        sayFor.push(opToPending(op));
      }
    }
    if (opsFor.length) topicOpsCache.set(key, opsFor);
    else topicOpsCache.delete(key);
    if (overlayFor.length) topicOverlayCache.set(key, overlayFor);
    else topicOverlayCache.delete(key);
    if (sayFor.length) pendingSayCache.set(key, sayFor);
    else pendingSayCache.delete(key);
  };

  const emitTopic = (key: string | undefined, optsEmit: { overlay: boolean; say: boolean }): void => {
    if (!key) return;
    rebuildTopic(key);
    topicSubs.get(key)?.emit();
    if (optsEmit.overlay) overlayTopicSubs.get(key)?.emit();
    if (optsEmit.say) saySubs.get(key)?.emit();
  };
  const emitOp = (opId: string): void => {
    opSubs.get(opId)?.emit();
  };

  const affectedTopics = (a?: PendingOp, b?: PendingOp): string[] => {
    const keys = new Set<string>();
    if (a?.topicKey) keys.add(a.topicKey);
    if (a?.viewKey) keys.add(a.viewKey);
    if (b?.topicKey) keys.add(b.topicKey);
    if (b?.viewKey) keys.add(b.viewKey);
    return [...keys];
  };

  const markLocalRemoved = (opId: string): void => {
    if (!opId) return;
    localRemoved.delete(opId);
    localRemoved.set(opId, nowFn());
    if (localRemoved.size > MAX_PERSISTED_OPS * 4) {
      const oldest: string | undefined = localRemoved.keys().next().value;
      if (oldest) localRemoved.delete(oldest);
    }
  };

  const durableList = (): PendingOp[] => {
    const nowMs: number = nowFn();
    const out: PendingOp[] = [];
    for (const op of map.values()) {
      if (!isDurableOp(op)) continue;
      const doneLimit: number = isAnswerBubbleOp(op) ? ANSWER_RUNNING_HOLD_MS : DONE_HOLD_MS;
      if (op.phase === 'done' && nowMs - (op.doneAt ?? op.updatedAt) >= doneLimit) continue;
      if (opExpired(op, nowMs)) continue;
      out.push(serializeForIdb(op));
    }
    return out.slice(-MAX_PERSISTED_OPS);
  };

  const mergePersistedEnvelope = (prevRaw: unknown, site: string, who: string, localItems: readonly PendingOp[], nowMs: number): PersistedEnvelope | undefined => {
    const items: PendingOp[] = mergeStoredOps(parsePersistedOps(prevRaw, site, who, nowMs), localItems, localRemoved, MAX_PERSISTED_OPS);
    if (!items.length) return undefined;
    return {
      v: PENDING_OPS_VERSION,
      site,
      who,
      savedAt: nowMs,
      ops: items,
    };
  };

  const doFlush = async (): Promise<boolean> => {
    if (!scopeSite || !scopeWho) return false;
    const st: PendingOpsStorage | null = getStorage();
    if (!st) {
      memoryFallback = true;
      return false;
    }
    const site: string = scopeSite;
    const who: string = scopeWho;
    const key: string = opsStorageKey(site, who);
    const items: PendingOp[] = durableList();
    const nowMs: number = nowFn();
    try {
      if (st.update) {
        await st.update(key, (prev: unknown) => mergePersistedEnvelope(prev, site, who, items, nowMs));
      } else {
        const prev: unknown = await st.get(key);
        const next: PersistedEnvelope | undefined = mergePersistedEnvelope(prev, site, who, items, nowMs);
        if (next === undefined) await st.del(key);
        else await st.set(key, next);
      }
      memoryFallback = false;
      return true;
    } catch {
      // 无痕模式、浏览器禁用 IndexedDB 或配额满时平滑退回内存，不中断交互
      memoryFallback = true;
      return false;
    }
  };

  const scheduleFlush = (): void => {
    if (!scopeSite || !scopeWho) return;
    if (flushScheduled) return;
    flushScheduled = true;
    queueMicrotask(() => {
      flushScheduled = false;
      flushPromise = flushPromise.then(() => doFlush(), () => doFlush());
    });
  };

  const trimMemory = (): void => {
    if (map.size <= KEEP_MEMORY_OPS) return;
    // 优先淘汰已终态的旧记录，绝不淘汰尚未确认的持久化操作、失败气泡和删掉记号（记号一丢，残留行就在这一页重新冒出来）
    for (const [id, op] of map.entries()) {
      if (map.size <= KEEP_MEMORY_OPS) break;
      if (isUnconfirmedPhase(op.phase)) continue;
      // 已办好的气泡在等你那一轮推回来（最多 ECHO_GRACE_MS，之后由对账收掉）：回执后的取数窗口过了（settled）也不淘汰，否则慢同步时气泡凭空消失
      if (isBubbleKind(op) && (isFailedPhase(op.phase) || op.phase === 'done')) continue;
      if (!isDurableOp(op) || isFailedPhase(op.phase) || op.settled) {
        map.delete(id);
      }
    }
  };

  const notifyChange = (prev: PendingOp | undefined, next: PendingOp | undefined, opId: string): void => {
    rebuildAll();
    const touchSnap: boolean = Boolean(
      (prev && SNAPSHOT_KINDS.has(prev.kind)) || (next && SNAPSHOT_KINDS.has(next.kind)),
    );
    const touchSay: boolean = isBubbleOp(prev) || isBubbleOp(next);
    if (touchSnap) rebuildSnap();
    const keys: string[] = affectedTopics(prev, next);
    for (const k of keys) emitTopic(k, { overlay: touchSnap, say: touchSay });
    emitOp(opId);
    if (touchSnap) snapSubs.emit();
    allSubs.emit();
    if ((prev && DURABLE_KINDS.has(prev.kind)) || (next && DURABLE_KINDS.has(next.kind))) {
      scheduleFlush();
    }
  };

  const upsert = (op: PendingOp): void => {
    const prev: PendingOp | undefined = map.get(op.opId);
    let nextOp: PendingOp = op;
    const slot: string = overwriteSlot(op);
    if (slot) {
      let replaced = false;
      for (const [id, existing] of map.entries()) {
        if (id !== op.opId && overwriteSlot(existing) === slot) {
          map.delete(id);
          markLocalRemoved(id);
          emitOp(id);
          replaced = true;
        }
      }
      if (replaced && !op.superseded) nextOp = { ...op, superseded: true };
    }
    // 同一道题重新提交时，自动清理此前失败/未送达的旧待发答题气泡，避免失败气泡堆积
    if (op.intent.type === 'answer' && isOverlayPhase(op.phase)) {
      const tok: string = op.intent.token;
      for (const [id, existing] of map.entries()) {
        if (
          id !== op.opId
          && existing.intent.type === 'answer'
          && existing.intent.token === tok
          && existing.topicKey === op.topicKey
          && (existing.phase === 'failed' || existing.phase === 'unsent')
        ) {
          map.delete(id);
          markLocalRemoved(id);
          emitOp(id);
        }
      }
    }
    if (isDurableOp(nextOp)) localRemoved.delete(nextOp.opId);
    else if (prev && isDurableOp(prev)) markLocalRemoved(nextOp.opId);
    map.delete(nextOp.opId);
    map.set(nextOp.opId, nextOp);
    trimMemory();
    notifyChange(prev, nextOp, nextOp.opId);
  };

  const patch = (opId: string, delta: Partial<PendingOp>): PendingOp | undefined => {
    const prev: PendingOp | undefined = map.get(opId);
    if (!prev) return undefined;
    const next: PendingOp = { ...prev, ...delta, updatedAt: delta.updatedAt ?? nowFn() };
    if (isDurableOp(next)) localRemoved.delete(opId);
    else if (isDurableOp(prev)) markLocalRemoved(opId);
    map.delete(opId);
    map.set(opId, next);
    notifyChange(prev, next, opId);
    return next;
  };

  const apply = (opId: string, ev: OpEvent, info: { message?: string } = {}): PendingOp | undefined => {
    const prev: PendingOp | undefined = map.get(opId);
    if (!prev) return undefined;
    const phase: PendingOpPhase = nextPhase(prev.phase, ev);
    if (phase === prev.phase) return prev;
    return patch(opId, enterPhase(phase, info, nowFn()));
  };

  const migrate = (oldOpId: string, newOpId: string): PendingOp | undefined => {
    if (!oldOpId || !newOpId || oldOpId === newOpId) return map.get(oldOpId);
    const prev: PendingOp | undefined = map.get(oldOpId);
    if (!prev) return map.get(newOpId);
    const next: PendingOp = { ...prev, opId: newOpId, updatedAt: nowFn() };
    markLocalRemoved(oldOpId);
    if (isDurableOp(next)) localRemoved.delete(newOpId);
    map.delete(oldOpId);
    map.delete(newOpId);
    map.set(newOpId, next);
    notifyChange(prev, next, newOpId);
    emitOp(oldOpId);
    return next;
  };

  const remove = (opId: string): boolean => {
    const prev: PendingOp | undefined = map.get(opId);
    if (!prev) return false;
    map.delete(opId);
    markLocalRemoved(opId);
    notifyChange(prev, undefined, opId);
    return true;
  };

  const removeMany = (opIds: readonly string[]): number => {
    const removed: PendingOp[] = [];
    for (const id of opIds) {
      const prev: PendingOp | undefined = map.get(id);
      if (!prev) continue;
      map.delete(id);
      markLocalRemoved(id);
      removed.push(prev);
    }
    if (!removed.length) return 0;
    rebuildAll();
    let touchSnap = false;
    let touchSay = false;
    let touchDurable = false;
    const keys = new Set<string>();
    for (const op of removed) {
      if (SNAPSHOT_KINDS.has(op.kind)) touchSnap = true;
      if (isBubbleOp(op)) touchSay = true;
      if (DURABLE_KINDS.has(op.kind)) touchDurable = true;
      if (op.topicKey) keys.add(op.topicKey);
      if (op.viewKey) keys.add(op.viewKey);
    }
    if (touchSnap) rebuildSnap();
    for (const k of keys) emitTopic(k, { overlay: touchSnap, say: touchSay });
    for (const op of removed) emitOp(op.opId);
    if (touchSnap) snapSubs.emit();
    allSubs.emit();
    if (touchDurable) scheduleFlush();
    return removed.length;
  };

  /** 发件箱里带回来的几行（话题轮次、大厅房间的响应都带）：排队中(new)、办好(done)、拒收(failed) 均按 nextPhase 改阶段
   *  （unsent/sending 遇到 new 也恢复为 waiting：POST 报错但网页服务其实收下了）。返回这次才变成拒收的几条 */
  const syncOutboxRows = (rows: readonly OutboxView[], nowMs: number): PendingOp[] => {
    const failedOps: PendingOp[] = [];
    for (const row of rows) {
      const cur: PendingOp | undefined = map.get(row.op_id);
      if (!cur) continue;
      if (row.state === 'new') {
        if (cur.phase !== 'unsent' && cur.phase !== 'sending') continue;
        const phase: PendingOpPhase = nextPhase(cur.phase, 'queued');
        if (phase === cur.phase) continue;
        patch(cur.opId, { ...enterPhase(phase, {}, nowMs), error: undefined, settled: false });
        continue;
      }
      if (row.state !== 'done' && row.state !== 'failed') continue;
      const phase: PendingOpPhase = nextPhase(cur.phase, row.state);
      if (phase === cur.phase) continue;
      const updated: PendingOp | undefined = patch(cur.opId, enterPhase(phase, { message: row.message || '' }, nowMs));
      if (updated && phase === 'failed') failedOps.push(updated);
    }
    return failedOps;
  };

  const reconcileSnapshot = (snap: SnapshotResponse, nowMs: number = nowFn()): string[] => {
    const gone: string[] = [];
    for (const op of map.values()) {
      if (!DURABLE_KINDS.has(op.kind) || isFailedPhase(op.phase)) continue;
      const intent: PendingIntent = op.intent;
      let extendedHold = false;
      if (isAnswerBubbleOp(op) && intent.type === 'answer' && op.topicKey) {
        const answerToken: string = intent.token;
        const t = snap.topics.find((x: SnapshotTopic) => x.key === op.topicKey);
        const open: boolean = snap.questions.some((q: QuestionView) => q.token === answerToken && q.state === 'open');
        const tone: string = t ? (t.view?.tone ?? t.tone ?? '') : '';
        const running: boolean = !!t && (LIVE_TONES.has(tone) || t.state === '在做');
        extendedHold = isAnswerBubbleExtendedHold(op, { open, running, echoed: false });
      }
      if (!retainOp(op, nowMs, isConvergedBySnapshot(op, snap, nowMs), extendedHold)) gone.push(op.opId);
    }
    if (gone.length) removeMany(gone);
    return gone;
  };

  const reconcileTurns = (topicKey: string, data: TurnsResponse, nowMs: number = nowFn()): { removed: string[]; failed: PendingOp[] } => {
    const failed: PendingOp[] = syncOutboxRows(data.outbox ?? [], nowMs);
    const gone: string[] = [];
    for (const op of map.values()) {
      if (op.topicKey !== topicKey && op.viewKey !== topicKey) continue;
      if (!DURABLE_KINDS.has(op.kind) || isFailedPhase(op.phase)) continue;
      const intent: PendingIntent = op.intent;
      let extendedHold = false;
      if (isAnswerBubbleOp(op) && intent.type === 'answer') {
        const open: boolean = !!data.question && data.question.token === intent.token && data.question.state === 'open';
        const tone: string = data.topic.view?.tone ?? data.topic.tone ?? '';
        const running: boolean = LIVE_TONES.has(tone) || data.topic.state === '在做' || data.turns.some((t: TurnView) => isRunningTurnStatus(t));
        const p: Pending = opToPending(op);
        const echoed: boolean = Boolean(findEchoedTurn(p, data.turns, !!intent.room) || hasSiblingAnswerEcho(op, p, data.turns));
        extendedHold = isAnswerBubbleExtendedHold(op, { open, running, echoed });
      }
      if (!retainOp(op, nowMs, isConvergedByTurns(op, data, nowMs), extendedHold)) gone.push(op.opId);
    }
    if (gone.length) removeMany(gone);
    return { removed: gone, failed };
  };

  const reconcileRoom = (data: RoomResponse, viewKeys?: readonly string[], nowMs: number = nowFn()): { removed: string[]; failed: PendingOp[] } => {
    const failed: PendingOp[] = syncOutboxRows(data.outbox ?? [], nowMs);
    const keySet: ReadonlySet<string> | null = viewKeys !== undefined ? new Set(viewKeys) : null;
    const gone: string[] = [];
    for (const op of map.values()) {
      if (!isBubbleOp(op) || isFailedPhase(op.phase)) continue;
      if (keySet && !keySet.has(op.viewKey ?? op.topicKey ?? '')) continue;
      if (!retainOp(op, nowMs, isEchoedInRoom(op, data, nowMs))) gone.push(op.opId);
    }
    if (gone.length) removeMany(gone);
    return { removed: gone, failed };
  };

  const hydrateFromList = (loaded: PendingOp[]): number => {
    let added = 0;
    let touchSnap = false;
    let touchSay = false;
    const keys = new Set<string>();
    for (const op of loaded) {
      if (map.has(op.opId)) continue;
      map.set(op.opId, op);
      added += 1;
      if (SNAPSHOT_KINDS.has(op.kind)) touchSnap = true;
      if (isBubbleOp(op)) touchSay = true;
      if (op.topicKey) keys.add(op.topicKey);
      if (op.viewKey) keys.add(op.viewKey);
    }
    if (!added) return 0;
    rebuildAll();
    if (touchSnap) rebuildSnap();
    for (const k of keys) emitTopic(k, { overlay: touchSnap, say: touchSay });
    for (const op of loaded) emitOp(op.opId);
    if (touchSnap) snapSubs.emit();
    allSubs.emit();
    return added;
  };

  const prime = async (site: string, who: string, waitMs: number = BOOT_WAIT_MS): Promise<number> => {
    if (!site || !who) return 0;
    scopeSite = site;
    scopeWho = who;
    if (primed) return 0;
    primed = true;
    const st: PendingOpsStorage | null = getStorage();
    if (!st) {
      memoryFallback = true;
      return 0;
    }
    const key: string = opsStorageKey(site, who);
    try {
      const reading: Promise<unknown> = st.get(key);
      const got: unknown = waitMs > 0 && typeof setTimeout === 'function'
        ? await Promise.race([reading, new Promise<'late'>((r) => setTimeout(() => r('late'), waitMs))])
        : await reading;
      if (got === 'late') {
        void reading.then((lateRaw: unknown) => {
          if (scopeSite !== site || scopeWho !== who) return;
          const items: PendingOp[] = parsePersistedOps(lateRaw, site, who, nowFn());
          if (items.length) hydrateFromList(items);
        }, () => {
          memoryFallback = true;
        });
        return 0;
      }
      const items: PendingOp[] = parsePersistedOps(got, site, who, nowFn());
      return hydrateFromList(items);
    } catch {
      memoryFallback = true;
      return 0;
    }
  };

  const setScope = async (site: string, who: string): Promise<void> => {
    const changed: boolean = scopeSite !== site || scopeWho !== who;
    scopeSite = site;
    scopeWho = who;
    if (changed) localRemoved.clear();
    const st: PendingOpsStorage | null = getStorage();
    if (!st) {
      memoryFallback = true;
      return;
    }
    const mine: string = opsStorageKey(site, who);
    try {
      if (changed) {
        const raw: unknown = await st.get(mine);
        const items: PendingOp[] = parsePersistedOps(raw, site, who, nowFn());
        if (items.length) hydrateFromList(items);
      }
      // 清理其他账号或站点留下的待确认记录，保证按当前页与账号严格隔离
      for (const k of await st.keys()) {
        if (k !== mine) await st.del(String(k));
      }
      if (durableList().length) await doFlush();
    } catch {
      memoryFallback = true;
    }
  };

  const clearStored = async (): Promise<void> => {
    localRemoved.clear();
    clearMemory();
    const st: PendingOpsStorage | null = getStorage();
    if (!st) return;
    try {
      await st.clear();
    } catch {
      memoryFallback = true;
    }
  };

  const clearMemory = (): void => {
    if (!map.size) return;
    const prevOps: PendingOp[] = [...map.values()];
    map.clear();
    allCache = EMPTY_OPS;
    snapCache = EMPTY_OPS;
    failedCache = EMPTY_PENDING;
    failedCacheSig = '';
    const keys = new Set<string>();
    for (const op of prevOps) {
      if (op.topicKey) keys.add(op.topicKey);
      if (op.viewKey) keys.add(op.viewKey);
    }
    topicOpsCache.clear();
    topicOverlayCache.clear();
    pendingSayCache.clear();
    for (const k of keys) {
      topicSubs.get(k)?.emit();
      overlayTopicSubs.get(k)?.emit();
      saySubs.get(k)?.emit();
    }
    for (const op of prevOps) emitOp(op.opId);
    snapSubs.emit();
    allSubs.emit();
  };

  return {
    get: (opId: string) => map.get(opId),
    all: () => allCache,
    snapshotOps: () => snapCache,
    topicOps: (key: string) => topicOpsCache.get(key) ?? EMPTY_OPS,
    topicOverlayOps: (key: string) => topicOverlayCache.get(key) ?? EMPTY_OPS,
    pendingSayOf: (viewKey: string) => pendingSayCache.get(viewKey) ?? EMPTY_PENDING,
    failedSays: () => failedCache,
    activeStopOf: (topicKey: string) => {
      let latest: PendingOp | undefined;
      for (const op of topicOpsCache.get(topicKey) ?? EMPTY_OPS) {
        if (op.kind === 'stop' && op.topicKey === topicKey && isOverlayPhase(op.phase)) {
          if (!latest || op.createdAt >= latest.createdAt) latest = op;
        }
      }
      return latest;
    },
    activeAnswerOf: (topicKey: string, token: string) => {
      if (!token) return undefined;
      let latest: PendingOp | undefined;
      for (const op of topicOpsCache.get(topicKey) ?? EMPTY_OPS) {
        if (op.kind === 'answer' && op.intent.type === 'answer' && op.intent.token === token) {
          if (!latest || op.createdAt >= latest.createdAt) latest = op;
        }
      }
      return latest;
    },
    activeQueueDropsOf: (topicKey: string) =>
      (topicOpsCache.get(topicKey) ?? EMPTY_OPS).filter(
        (op: PendingOp) => op.kind === 'queue_drop' && op.topicKey === topicKey && isOverlayPhase(op.phase),
      ),
    activeQueueEditsOf: (topicKey: string) =>
      (topicOpsCache.get(topicKey) ?? EMPTY_OPS).filter(
        (op: PendingOp) => op.kind === 'queue_edit' && op.topicKey === topicKey && isOverlayPhase(op.phase),
      ),
    unconfirmedDurable: () => {
      const nowMs: number = nowFn();
      const out: PendingOp[] = [];
      for (const op of map.values()) {
        if (!DURABLE_KINDS.has(op.kind)) continue;
        if (!isUnconfirmedPhase(op.phase)) continue;
        if (nowMs - op.createdAt >= PENDING_OP_TTL_MS) continue;
        out.push(op);
      }
      return out;
    },
    upsert,
    patch,
    apply,
    migrate,
    remove,
    removeMany,
    reconcileSnapshot,
    reconcileTurns,
    reconcileRoom,
    subscribeAll: (cb: () => void) => allSubs.subscribe(cb),
    subscribeSnapshot: (cb: () => void) => snapSubs.subscribe(cb),
    subscribeTopic: (key: string, cb: () => void) => {
      let set = topicSubs.get(key);
      if (!set) {
        set = createSubscribers();
        topicSubs.set(key, set);
      }
      return set.subscribe(cb);
    },
    subscribeTopicOverlay: (key: string, cb: () => void) => {
      let set = overlayTopicSubs.get(key);
      if (!set) {
        set = createSubscribers();
        overlayTopicSubs.set(key, set);
      }
      return set.subscribe(cb);
    },
    subscribePendingSay: (viewKey: string, cb: () => void) => {
      let set = saySubs.get(viewKey);
      if (!set) {
        set = createSubscribers();
        saySubs.set(viewKey, set);
      }
      return set.subscribe(cb);
    },
    subscribeOp: (opId: string, cb: () => void) => {
      let set = opSubs.get(opId);
      if (!set) {
        set = createSubscribers();
        opSubs.set(opId, set);
      }
      return set.subscribe(cb);
    },
    setScope,
    prime,
    flush: async () => {
      flushPromise = flushPromise.then(() => doFlush(), () => doFlush());
      return flushPromise;
    },
    clearStored,
    clearMemory,
    isMemoryFallback: () => memoryFallback,
  };
}

/** 网页全局唯一的 pendingOps 薄仓 */
export const pendingOps: PendingOpsStore = createPendingOpsStore();

/** 冷启动入口（mountApp.tsx）在渲染前调一次：按当前页与最近登录身份从 IndexedDB 恢复未确认发件与操作 */
export async function primePendingOps(waitMs: number = BOOT_WAIT_MS): Promise<number> {
  if (typeof window === 'undefined') return 0;
  const site: string = siteOf(window.location);
  let who = '';
  try {
    who = browserStore()?.getItem(SNAP_WHO) ?? '';
  } catch {
    who = '';
  }
  if (!who) return 0;
  return pendingOps.prime(site, who, waitMs);
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('pagehide', () => {
    void pendingOps.flush();
  });
}
if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') void pendingOps.flush();
  });
}
