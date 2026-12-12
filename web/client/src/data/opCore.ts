/**
 * 乐观操作的纯核心：一条网页发出的操作在本页走到哪（阶段怎么变）、对账时还留不留、叠不叠到视图上、
 * 多个标签页往 IndexedDB 合并时谁说了算。没有 DOM、IndexedDB、计时器和订阅，pendingOps 的薄仓和发件流程（sendOp.ts、
 * conv-store.ts）改阶段都只走 nextPhase，不再各自直接写 phase。
 *
 * formal/CoveyFormal/WebOps.lean 是这里的 Lean 模型：阶段转移表、对账去留和叠加判定在那里证明并导出对拍用例
 * （tests/golden/formal/web_ops.json），scripts/formal-web-ops.test.mjs 逐条核对；改这里的规则先改模型（formal/README.md）。
 * 只用类型导入，不带运行时依赖，Formal models 工作流不装 npm 包也能跑对拍。
 */
import type { PendingIntent, PendingOp, PendingOpPhase } from './pendingOps';

/** 本页收到的、会改一条操作阶段的消息 */
export type OpEvent =
  /** 网页服务收下了（POST 回来了，Covey 还没办） */
  | 'posted'
  /** 没送到网页服务：POST 报错，或刷新后回执说查无此单 */
  | 'lost'
  /** 回执说它还排在发件箱里没办（刷新后或切回前台重查） */
  | 'queued'
  /** 等满了没回音，或页面走开了、重查时网络不通 */
  | 'timeout'
  /** Covey 办好了（回执或发件箱那一行） */
  | 'done'
  /** Covey 明确拒收 */
  | 'failed';

export const OP_PHASES: readonly PendingOpPhase[] = ['sending', 'waiting', 'awaiting_confirm', 'done', 'failed', 'unsent'];
export const OP_EVENTS: readonly OpEvent[] = ['posted', 'lost', 'queued', 'timeout', 'done', 'failed'];

/** IndexedDB 中未确认操作的最长保留时长（24 小时），防止陈旧孤儿条目永久滞留 */
export const PENDING_OP_TTL_MS = 24 * 60 * 60 * 1000;
/** 回执已确认（done）但服务端快照尚未对齐时的最长过渡保护时长 */
export const DONE_HOLD_MS = 60_000;
/** 已确认答题气泡在题已关且话题持续运行时等待回答轮次推回的最长过渡保护时长（10 分钟） */
export const ANSWER_RUNNING_HOLD_MS = 10 * 60_000;

/** Covey 已经下了结论（办好或拒收）：只认第一次，之后晚到、重复、乱序的回执都不再改它 */
export const isVerdictPhase = (phase: PendingOpPhase): boolean => phase === 'done' || phase === 'failed';

/**
 * 收到一条消息后的阶段。几条规矩：
 * - Covey 的结论只认第一次：办好、拒收之后，晚到的超时、POST 回包、另一个来源的同一结论都不改它
 *   （以前回执等满超时会把发件箱已经说拒收的操作改回“等 Covey 确认”，乐观叠加又挂回去，最长挂 24 小时）；
 * - 没送到（lost）只改还没确认的：Covey 那边已经办好的，不因为这页的 POST 报错画成“没发出去”，免得你再发一遍；
 * - 超时只把发送中、等回执的改成“等 Covey 确认”；
 * - 有服务端的说法（queued、done、failed）时，“没发出去”的也认：请求报错但网页服务其实收下了。
 */
export function nextPhase(phase: PendingOpPhase, ev: OpEvent): PendingOpPhase {
  if (isVerdictPhase(phase)) return phase;
  switch (ev) {
    case 'done':
    case 'failed':
      return ev;
    case 'queued':
      return 'waiting';
    case 'posted':
      return phase === 'sending' ? 'waiting' : phase;
    case 'lost':
      return 'unsent';
    case 'timeout':
      return phase === 'sending' || phase === 'waiting' ? 'awaiting_confirm' : phase;
  }
}

/** 进入一个新阶段时一起改的字段（phase 没变时不调用）：办好记下 doneAt，拒收、没送到的不再等回执后的取数 */
export function enterPhase(phase: PendingOpPhase, info: { message?: string }, nowMs: number): Partial<PendingOp> {
  switch (phase) {
    case 'done':
      return { phase, message: info.message ?? '', doneAt: nowMs, updatedAt: nowMs };
    case 'failed':
      return { phase, message: info.message ?? '', error: info.message ?? '', settled: true, updatedAt: nowMs };
    case 'unsent':
      return { phase, error: info.message ?? '', settled: true, updatedAt: nowMs };
    case 'awaiting_confirm':
      return { phase, settled: false, updatedAt: nowMs };
    default:
      return { phase, updatedAt: nowMs };
  }
}

/** 这个阶段的操作要不要叠到视图上：发出去还没被拒的都叠；拒收、没送到的不叠 */
export const isOverlayPhase = (phase: PendingOpPhase): boolean =>
  phase === 'sending' || phase === 'waiting' || phase === 'awaiting_confirm' || phase === 'done';

export const isUnconfirmedPhase = (phase: PendingOpPhase): boolean =>
  phase === 'sending' || phase === 'waiting' || phase === 'awaiting_confirm';

/** 失败没处理的：没发到网页服务（unsent）或 Covey 拒收（failed） */
export const isFailedPhase = (phase: PendingOpPhase): boolean => phase === 'failed' || phase === 'unsent';

type Timed = Pick<PendingOp, 'phase' | 'createdAt' | 'updatedAt' | 'doneAt'>;

const doneAge = (op: Timed, nowMs: number): number => nowMs - (op.doneAt ?? op.updatedAt);
const doneHoldMs = (extendedHold: boolean): number => (extendedHold ? ANSWER_RUNNING_HOLD_MS : DONE_HOLD_MS);

/** 现在还叠不叠到视图上：办好的默认再叠 DONE_HOLD_MS，答题运行中扩展上限为 ANSWER_RUNNING_HOLD_MS，其余叠到 24 小时 */
export function overlayFresh(op: Timed, nowMs: number, extendedHold = false): boolean {
  if (!isOverlayPhase(op.phase)) return false;
  if (op.phase === 'done') return doneAge(op, nowMs) < doneHoldMs(extendedHold);
  return nowMs - op.createdAt < PENDING_OP_TTL_MS;
}

/**
 * 对账（新快照、话题轮次、大厅房间到了）时这条还留不留。converged：服务端的数据已经是它要的样子（各类操作怎么算见
 * pendingOps.ts 的 isConvergedBySnapshot、isConvergedByTurns）。
 * - 拒收、没送到的气泡对账不收，等你删掉或重发（过期另算，见 opExpired）；
 * - 发出去还没确认的，不到 24 小时、服务端也还没对上，一直留着，乐观状态不闪回；
 * - 办好的默认最多再留 DONE_HOLD_MS（1 分钟），题已关且话题仍在做的答题气泡放宽到 ANSWER_RUNNING_HOLD_MS（10 分钟）；服务端对上了马上收。
 */
export function retainOp(op: Timed, nowMs: number, converged: boolean, extendedHold = false): boolean {
  if (isFailedPhase(op.phase)) return true;
  if (nowMs - op.createdAt >= PENDING_OP_TTL_MS) return false;
  if (op.phase === 'done' && doneAge(op, nowMs) >= doneHoldMs(extendedHold)) return false;
  return !converged;
}

/**
 * 同一个槽位上的操作后发的盖过先发的（同一话题的置顶、改名、换配置……）。返回空串表示不和别的操作抢槽位。
 */
export function overwriteSlot(op: Pick<PendingOp, 'intent' | 'topicKey' | 'projectKey'>): string {
  const it: PendingIntent = op.intent;
  if (
    it.type === 'topic_pin'
    || it.type === 'topic_rename'
    || it.type === 'topic_move'
    || it.type === 'seen'
    || it.type === 'switch'
    || it.type === 'recover'
  ) {
    return op.topicKey ? `${it.type}:${op.topicKey}` : '';
  }
  if (it.type === 'project_rename' || it.type === 'project_avatar') {
    return op.projectKey ? `${it.type}:${op.projectKey}` : '';
  }
  // 重开、收尾和停止改的是同一个状态：后点的盖过先点的（停了又马上继续或收尾）
  if (it.type === 'project_reopen' || it.type === 'project_finish' || it.type === 'project_stop') {
    return op.projectKey ? `project_state:${op.projectKey}` : '';
  }
  if (it.type === 'answer') {
    return op.topicKey ? `answer:${op.topicKey}:${it.token}` : '';
  }
  if (it.type === 'queue_edit') {
    return op.topicKey ? `queue_edit:${op.topicKey}:${it.jobId}` : '';
  }
  return '';
}

/**
 * 几个标签页共用一份 IndexedDB 记录时，把本页要存的（local）并进库里现有的（remote）：
 * - 本页明确收掉、删掉、换掉的（removed）不从库里复活；
 * - 同一条按 updatedAt 新的为准，一样新时本页的为准；删掉记号粘住：另一个标签页晚一步把同一条重查成 failed 时，
 *   不把这边的删掉覆盖回去；
 * - 本页的一条占了某个槽位，库里只有别的标签页才有的同槽位、不比它新的操作拿掉；本页自己的几条互不拿掉
 *   （以前按本页的先后互相拿掉，刷新后本页还在等回执的那条就没了）；
 * - 最多留最后 cap 条。
 */
export function mergeStoredOps(
  remote: readonly PendingOp[],
  local: readonly PendingOp[],
  removed: { has(opId: string): boolean },
  cap: number,
): PendingOp[] {
  const merged = new Map<string, PendingOp>();
  for (const rop of remote) {
    if (removed.has(rop.opId)) continue;
    merged.set(rop.opId, rop);
  }
  const mine = new Set<string>(local.map((op: PendingOp) => op.opId));
  for (const lop of local) {
    const existing: PendingOp | undefined = merged.get(lop.opId);
    const winner: PendingOp = !existing || lop.updatedAt >= existing.updatedAt ? lop : existing;
    const dismissed: boolean = winner.phase === 'failed' && (lop.dismissed === true || existing?.dismissed === true);
    merged.set(lop.opId, dismissed && !winner.dismissed ? { ...winner, dismissed: true } : winner);
  }
  for (const lop of local) {
    const slot: string = overwriteSlot(lop);
    if (!slot) continue;
    for (const [id, other] of merged.entries()) {
      if (!mine.has(id) && overwriteSlot(other) === slot && other.updatedAt <= lop.updatedAt) merged.delete(id);
    }
  }
  return [...merged.values()].slice(-cap);
}
