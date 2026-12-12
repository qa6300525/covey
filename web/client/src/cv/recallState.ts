/**
 * 快停、撤回、空框上键回拉、已停止空轮次瘦身与超宽单图展示的纯状态机工具。
 * 零 DOM / React 依赖，供 Composer / Conversation / chatTurn / TurnImages 与单测共用。
 */
import type { OutboxView, QueuedJobView, SayDelivery, SayFile, SayPayload, SayQuote, TurnImage, TurnView } from '@shared/api.interface';
import type { Pending, PendingFile, PendingOp, PendingOpsStore } from '@client/src/data/pendingOps';
import { cleanQueuedEscapes } from './queuedState';

/** 单张超宽横图阈值：宽高比超过 2.4 时切换为完整 contain 展示，避免 cover 居中裁切露出大片空白 */
export const ULTRA_WIDE_IMAGE_RATIO = 2.4;

/** 双击 Esc 触发「停并重改」的最大间隔（毫秒） */
export const ESC_DOUBLE_WINDOW_MS = 650;

const REUSE_HEX_RE = /^[0-9a-f]{16,64}$/iu;
const MAX_REUSE_IMAGES = 9;

const STOPPED_TEMPLATE_RE = /^任务\s*#\d+\s*已停止[。.]?(?:(?:你撤回了这条消息，任务随之停下[。.]?)?已保存的结果和记录保留在[^。\n]+[。.]?)?(?:还有\s*\d+\s*件事在做[。.]?)?$/u;
const UNSTARTED_CANCEL_RE = /^没开工，已取消(?:（[^）\n]{1,60}）)?$/u;

export interface SingleSentImageSpec {
  wide: boolean;
  width: string;
  aspectRatio?: string;
}

/** 计算单张用户发送图片的布局规格：超宽横图完整展示不裁切，常规横图与竖图保持原比例约束 */
export function singleSentImageSpec(
  img: Pick<TurnImage, 'id' | 'w' | 'h' | 'gone'> & { src?: string },
  naturalWide = false,
): SingleSentImageSpec {
  const missing: boolean = Boolean(img.gone) || (!img.id && !img.src);
  if (missing) {
    return { wide: false, width: 'min(100%, 160px)', aspectRatio: String(4 / 3) };
  }
  const hasDim: boolean = Boolean(img.w && img.h && img.w > 0 && img.h > 0);
  const ratio: number | null = hasDim ? (img.w as number) / (img.h as number) : null;
  if (naturalWide || (ratio !== null && ratio > ULTRA_WIDE_IMAGE_RATIO)) {
    return { wide: true, width: 'min(100%, 420px)' };
  }
  const r: number = ratio ?? 4 / 3;
  return {
    wide: false,
    width: r >= 1 ? 'min(100%, 360px)' : 'min(100%, 200px)',
    aspectRatio: String(Math.min(Math.max(r, 0.75), ULTRA_WIDE_IMAGE_RATIO)),
  };
}

/** 去掉服务端为已同步图片自动拼接的尾部“附件：图片 N 张”行（展示用户气泡时使用：有文件或下载失败的行照留） */
export function stripSentImageLine(text: string, images?: readonly TurnImage[]): string {
  const sentImgs: readonly TurnImage[] = (images ?? []).filter((i: TurnImage) => (i.kind ?? 'sent') === 'sent');
  const sent: number = sentImgs.length;
  if (!sent) return text;
  const activeSent: number = sentImgs.filter((i: TurnImage) => !i.gone).length;
  return text
    .replace(/\n?附件：图片 (\d+) 张(?=$|\n)/u, (line: string, n: string) => {
      const count: number = Number(n);
      return count === sent || (activeSent > 0 && count === activeSent) ? '' : line;
    })
    .trimEnd();
}

const TRAILING_ATTACHMENT_SUMMARY_RE =
  /(?:^|\n)附件：((?:(?:图片 \d+ 张(?:、文件 (\d+) 个)?|文件 (\d+) 个)(?:（[^）\n]+）)?(?:，(\d+) 个下载失败)?|(\d+) 个下载失败))\s*$/u;

export interface StrippedAttachmentSummary {
  text: string;
  hasFiles: boolean;
  summary?: string;
}

/** 剥离撤回/编辑重发正文尾部的服务端附件摘要行（含图片、文件、文件名括号与下载失败等全部格式） */
export function stripAttachmentSummaryLine(text: string): StrippedAttachmentSummary {
  let cur: string = text.trimEnd();
  let hasFiles = false;
  let summary: string | undefined;
  while (cur) {
    const m: RegExpExecArray | null = TRAILING_ATTACHMENT_SUMMARY_RE.exec(cur);
    if (!m) break;
    const filesA: number = m[2] ? Number(m[2]) : 0;
    const filesB: number = m[3] ? Number(m[3]) : 0;
    const failedA: number = m[4] ? Number(m[4]) : 0;
    const failedB: number = m[5] ? Number(m[5]) : 0;
    if (filesA > 0 || filesB > 0 || failedA > 0 || failedB > 0) hasFiles = true;
    summary = summary ?? m[1];
    cur = cur.slice(0, m.index).trimEnd();
  }
  return { text: cur, hasFiles, ...(summary ? { summary } : {}) };
}

/** 判断一条已停止的助手轮次是否仅为无实质回答内容的系统模板句（可收拢为克制单行） */
export function isStoppedTemplateTurn(
  turn: Pick<TurnView, 'status' | 'body' | 'images' | 'artifacts' | 'delivery' | 'started_topics' | 'handed' | 'notes'>,
): boolean {
  if (turn.status !== 'stopped') return false;
  if (
    turn.images?.length
    || turn.artifacts?.length
    || turn.delivery
    || turn.started_topics?.length
    || turn.handed?.length
    || turn.notes?.length
  ) {
    return false;
  }
  const trimmed: string = (turn.body ?? '').trim();
  if (!trimmed) return true;
  if (trimmed.includes('\n')) return false;
  return STOPPED_TEMPLATE_RE.test(trimmed) || UNSTARTED_CANCEL_RE.test(trimmed);
}

export interface DoubleEscResult {
  action: 'ignore' | 'arm' | 'trigger';
  nextLastAt: number;
}

/** 双击 Esc 状态推进：严格门控聚焦窗格、运行中且无打开浮层/组字态 */
export function advanceDoubleEsc(
  lastAt: number,
  nowMs: number,
  gate: { paneFocused: boolean; active: boolean; blocked: boolean },
): DoubleEscResult {
  if (!gate.paneFocused || !gate.active || gate.blocked) {
    return { action: 'ignore', nextLastAt: 0 };
  }
  if (lastAt > 0 && nowMs >= lastAt && nowMs - lastAt <= ESC_DOUBLE_WINDOW_MS) {
    return { action: 'trigger', nextLastAt: 0 };
  }
  return { action: 'arm', nextLastAt: nowMs };
}

/** 对话区双击 Esc 停止与空框 ↑ 回拉的全局浮层拦截选择器（含工作区浮层态的全局宽笔记栏） */
export const RECALL_BLOCKING_OVERLAY_SELECTOR = '[role="dialog"], [role="alertdialog"], [role="menu"], [data-radix-popper-content-wrapper], [data-testid="mention-list"], [data-testid="global-note-rail"][data-note-mode="overlay"], .lb, .composer.big';

/** 焦点或按键目标位于笔记栏与笔记内容体内时拦截对话区双击 Esc 停止 */
export const RECALL_BLOCKING_TARGET_SELECTOR = '[data-testid="note-body"], [data-testid="global-note-rail"]';

export function isRecallDomBlocked(rootEl: ParentNode | null, eventTarget?: EventTarget | null): boolean {
  if (typeof document === 'undefined') return false;
  if (document.querySelector(RECALL_BLOCKING_OVERLAY_SELECTOR)) {
    return true;
  }
  if (rootEl?.querySelector('[aria-expanded="true"][aria-haspopup="menu"]')) return true;
  if (typeof Element !== 'undefined' && eventTarget instanceof Element) {
    if (eventTarget.closest(RECALL_BLOCKING_TARGET_SELECTOR)) return true;
    const editable = eventTarget.closest('input, textarea, [contenteditable="true"]');
    if (editable && (!rootEl || !rootEl.contains(editable))) return true;
  }
  return false;
}

export interface OwnerTurnImageMap {
  turnKey: string;
  sentImages: { id: string; gone?: boolean }[];
}

export interface RecallDraft {
  source: 'running' | 'stopped' | 'failed' | 'queued';
  text: string;
  files?: PendingFile[];
  reuseImages?: string[];
  ownerTurnKeys?: string[];
  /** 每个原用户输入轮次中全部 sent 图片的原始顺序（含 gone 项占位），用于按 id 精确对齐本地缩略图 */
  ownerImageMaps?: OwnerTurnImageMap[];
  pendingId?: string;
  jobId?: string;
  hasAttachments?: boolean;
  /** 原轮次包含非图片文件或下载失败的附件，历史轮次无法自动还原文件句柄，需提示用户重新添加 */
  hadFiles?: boolean;
  fileSummary?: string;
}

type RecallTurnLike = Pick<
  TurnView,
  'key' | 'seq' | 'role' | 'status' | 'body' | 'display' | 'job_id' | 'topic_key' | 'images' | 'auto' | 'answers' | 'merged'
>;

function cleanOwnerTurn(t: RecallTurnLike): StrippedAttachmentSummary {
  const base: string = (t.display ?? t.body ?? '').trim();
  const stripped = stripAttachmentSummaryLine(base);
  const cleaned: string = cleanQueuedEscapes(stripSentImageLine(stripped.text, t.images)).trim();
  return { ...stripped, text: cleaned };
}

function sentReuseIdsOf(turns: readonly RecallTurnLike[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const t of turns) {
    for (const img of t.images ?? []) {
      if ((img.kind ?? 'sent') !== 'sent' || img.gone) continue;
      const id: string = String(img.id || '').trim().toLowerCase();
      if (!REUSE_HEX_RE.test(id) || seen.has(id)) continue;
      seen.add(id);
      out.push(id);
      if (out.length >= MAX_REUSE_IMAGES) return out;
    }
  }
  return out;
}

function sameTopic(t: RecallTurnLike, topicKey: string): boolean {
  return !t.topic_key || !topicKey || t.topic_key === topicKey;
}

function collectPrecedingOwners(
  turns: readonly RecallTurnLike[],
  beforeIdx: number,
  topicKey: string,
): { owners: RecallTurnLike[]; sawNonRecallable: boolean } {
  const owners: RecallTurnLike[] = [];
  let sawNonRecallable = false;
  for (let i = beforeIdx - 1; i >= 0; i -= 1) {
    const t: RecallTurnLike = turns[i];
    if (!sameTopic(t, topicKey)) continue;
    if (t.role === 'owner') {
      if (t.merged || t.auto || t.answers?.length) {
        if (t.auto || t.answers?.length) sawNonRecallable = true;
        continue;
      }
      owners.unshift(t);
      continue;
    }
    if (owners.length > 0 || sawNonRecallable || t.role === 'agent') break;
  }
  return { owners, sawNonRecallable };
}

function buildRecallDraftFromOwners(
  owners: readonly RecallTurnLike[],
  source: 'running' | 'stopped',
  jobId?: string,
): RecallDraft | null {
  const cleaned = owners.map(cleanOwnerTurn);
  const text: string = cleaned.map((c) => c.text).filter(Boolean).join('\n\n');
  const reuseImages: string[] = sentReuseIdsOf(owners);
  const ownerImageMaps: OwnerTurnImageMap[] = owners
    .map((o: RecallTurnLike): OwnerTurnImageMap => ({
      turnKey: o.key,
      sentImages: (o.images ?? [])
        .filter((img: TurnImage) => (img.kind ?? 'sent') === 'sent')
        .map((img: TurnImage) => ({ id: String(img.id || '').trim().toLowerCase(), ...(img.gone ? { gone: true } : {}) })),
    }))
    .filter((entry: OwnerTurnImageMap) => entry.sentImages.length > 0);
  const hadFiles: boolean = cleaned.some((c) => c.hasFiles);
  const fileSummary: string | undefined = cleaned.find((c) => c.hasFiles && c.summary)?.summary;
  if (!text && !reuseImages.length && !hadFiles) return null;
  return {
    source,
    text,
    ...(reuseImages.length ? { reuseImages } : {}),
    ownerTurnKeys: owners.map((o) => o.key),
    ...(ownerImageMaps.length ? { ownerImageMaps } : {}),
    ...(jobId ? { jobId } : {}),
    ...(hadFiles ? { hadFiles: true } : {}),
    ...(fileSummary ? { fileSummary } : {}),
  };
}

/** 提取指定运行中或刚停止轮次对应的用户输入（文字与未过期图片 id），供「停并重改 / 编辑重发」无损回填 */
export function extractRecallFromRound(
  turns: readonly RecallTurnLike[],
  topicKey: string,
  targetJobId?: string,
  pending?: readonly Pending[],
): RecallDraft | null {
  let agentIdx = -1;
  const wanted: string = (targetJobId ?? '').trim();
  if (wanted) {
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const t = turns[i];
      if (t.role === 'agent' && sameTopic(t, topicKey) && (t.job_id ?? '').trim() === wanted) {
        agentIdx = i;
        break;
      }
    }
  }
  if (agentIdx < 0) {
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const t = turns[i];
      if (t.role === 'agent' && sameTopic(t, topicKey) && (t.status === 'running' || t.status === 'stopped')) {
        agentIdx = i;
        break;
      }
    }
  }
  const matchedAgent: RecallTurnLike | undefined = agentIdx >= 0 ? turns[agentIdx] : undefined;
  const source: 'running' | 'stopped' = matchedAgent?.status === 'stopped' ? 'stopped' : 'running';
  const resolvedJobId: string = (matchedAgent?.job_id ?? wanted).trim();
  const { owners, sawNonRecallable } = agentIdx >= 0
    ? collectPrecedingOwners(turns, agentIdx, topicKey)
    : collectPrecedingOwners(turns, turns.length, topicKey);

  if (owners.length > 0) {
    const draft = buildRecallDraftFromOwners(owners, source, resolvedJobId);
    if (draft) return draft;
  }

  // 自动唤醒轮或问题卡回答轮没有用户新发文本，绝不能从 pending 兜底误抓刚排队的下一轮消息
  if (matchedAgent?.auto || sawNonRecallable) return null;

  // 刚发出不到一帧、尚未回显进 turns 时，从 pending 兜底取最新一条非排队、非失败、非答题的当前话题发件
  if (pending?.length) {
    for (let i = pending.length - 1; i >= 0; i -= 1) {
      const p: Pending = pending[i];
      if (p.delivery === 'queue' || p.phase === 'failed' || p.kind === 'answer') continue;
      if (p.targetTopicKey && topicKey && p.targetTopicKey !== topicKey) continue;
      if (p.text.trim() || p.files?.length || p.reuseImages?.length) {
        return {
          source,
          text: restorePendingDraftText(p),
          ...(p.files?.length ? { files: p.files } : {}),
          ...(p.reuseImages?.length ? { reuseImages: p.reuseImages } : {}),
          pendingId: p.id,
          ...(resolvedJobId ? { jobId: resolvedJobId } : {}),
        };
      }
    }
  }
  return null;
}

/** 结合当前轮的 owner 列表提取单轮编辑重发草稿（用于已停止单行右侧「编辑重发」按钮） */
export function extractRecallFromOwners(owners: readonly RecallTurnLike[]): RecallDraft | null {
  const valid: RecallTurnLike[] = owners.filter((o) => o.role === 'owner' && !o.merged && !o.auto && !o.answers?.length);
  if (!valid.length) return null;
  return buildRecallDraftFromOwners(valid, 'stopped');
}

/** 失败气泡放回输入框时还原原文：答题气泡只还原底部补充或手写回答，普通消息保留 @ 胶囊记号（rawText）与引用头部 */
export function restorePendingDraftText(p: Pick<Pending, 'kind' | 'text' | 'rawText' | 'quote' | 'restoreDraft' | 'note'>): string {
  if (p.kind === 'answer') {
    return (p.restoreDraft ?? p.note ?? '').trim();
  }
  const raw: string = (p.rawText ?? '').trim();
  if (!raw) return p.text;
  if (!p.quote) return raw;
  const splitAt: number = p.text.indexOf('\n\n');
  if (p.text.startsWith('> ') && splitAt > 0) {
    return `${p.text.slice(0, splitAt)}\n\n${raw}`;
  }
  return raw;
}

/**
 * 空输入框按 ↑ 回拉候选解析（严格单窗格聚焦、空草稿、无候选/浮层门控）：
 * 优先级：发送失败气泡 > 可撤回的无附件最新排队消息 > 刚手动停掉轮次。
 */
export function pickUpArrowRecall(opts: {
  draft: string;
  paneFocused: boolean;
  blocked: boolean;
  pending: readonly Pending[];
  outbox: readonly Pick<OutboxView, 'op_id' | 'state'>[];
  queuedJobs: readonly QueuedJobView[];
  turns: readonly RecallTurnLike[];
  topicKey: string;
  lastStoppedJobId?: string;
  /** 是否有权撤回排队消息（对应 topicAllows(topic, 'stop')）；无权限时不拉回排队项防双发 */
  canWithdrawQueued?: boolean;
  /** 正在撤回中的排队任务号（含 pendingOps queue_drop 乐观态与 ↑ 撤回在途项），禁止重复拉回 */
  droppingJobIds?: ReadonlySet<string>;
}): RecallDraft | null {
  if (!opts.paneFocused || opts.blocked || opts.draft.trim().length > 0) return null;

  // 1. 最新发送失败的气泡
  const failedOps = new Set<string>(opts.outbox.filter((o) => o.state === 'failed').map((o) => o.op_id));
  for (let i = opts.pending.length - 1; i >= 0; i -= 1) {
    const p: Pending = opts.pending[i];
    if (p.phase !== 'failed' && !failedOps.has(p.id)) continue;
    if (!restorePendingDraftText(p).trim() && !p.files?.length && !p.reuseImages?.length) continue;
    return {
      source: 'failed',
      text: restorePendingDraftText(p),
      ...(p.files?.length ? { files: p.files } : {}),
      ...(p.reuseImages?.length ? { reuseImages: p.reuseImages } : {}),
      pendingId: p.id,
    };
  }

  // 2. 最新可撤回且不含附件的排队消息（带附件项需在排队气泡原地修改以保留附件；无 stop 权限与撤回中项跳过防双发）
  if (opts.canWithdrawQueued !== false) {
    for (let i = opts.queuedJobs.length - 1; i >= 0; i -= 1) {
      const job: QueuedJobView = opts.queuedJobs[i];
      if (job.truncated) continue;
      if (opts.droppingJobIds?.has(job.job_id)) continue;
      if (job.attachments?.length) continue;
      const text: string = job.body_empty ? '' : cleanQueuedEscapes(job.text);
      if (!text.trim()) continue;
      return {
        source: 'queued',
        text,
        jobId: job.job_id,
      };
    }
  }

  // 3. 刚手动停掉的一轮（仅当最新非事件轮次确为 stopped 时生效，避免已结束多轮后的陈旧 lastStoppedJobId 误拉旧话）
  let latestNonEvent: RecallTurnLike | undefined;
  for (let i = opts.turns.length - 1; i >= 0; i -= 1) {
    const t = opts.turns[i];
    if (t.role === 'event' || !sameTopic(t, opts.topicKey)) continue;
    latestNonEvent = t;
    break;
  }
  const latestStopped: boolean = latestNonEvent?.role === 'agent' && latestNonEvent.status === 'stopped';
  if (latestStopped) {
    const stoppedJobId: string = (latestNonEvent?.job_id ?? opts.lastStoppedJobId ?? '').trim();
    const recalled = extractRecallFromRound(opts.turns, opts.topicKey, stoppedJobId || undefined);
    if (recalled) return { ...recalled, source: 'stopped' };
  }

  return null;
}

export type StopOutcomePhase = 'done' | 'failed' | 'unsent' | 'timeout';

export interface StopRecallDecision {
  shouldRestore: boolean;
  shouldRecordStoppedJob: boolean;
  notice?: string;
}

/** 「停并重改」拿到停止回执后的决策：仅确认停止成功（done）才回填输入框，避免停止失败或超期时双发 */
export function decideStopAndRecallOutcome(phase: StopOutcomePhase, draft: RecallDraft | null): StopRecallDecision {
  if (phase === 'done') {
    if (!draft) {
      return { shouldRestore: false, shouldRecordStoppedJob: true, notice: '已停止当前任务' };
    }
    const notice: string = draft.hadFiles
      ? (draft.text || draft.reuseImages?.length
        ? '已停止并将原消息放回输入框；原文件附件需重新添加'
        : '已停止当前任务；原消息仅含文件附件，需重新添加')
      : '已停止并将原消息放回输入框';
    return { shouldRestore: true, shouldRecordStoppedJob: true, notice };
  }
  if (phase === 'timeout') {
    return {
      shouldRestore: false,
      shouldRecordStoppedJob: false,
      notice: '正在等 Covey 确认停止，暂未放回输入框；确认停下后可点「编辑重发」或按 ↑ 取回',
    };
  }
  return { shouldRestore: false, shouldRecordStoppedJob: false };
}

export interface QueuedRecallDecision {
  shouldFill: boolean;
  toastKind?: 'error' | 'message';
  notice?: string;
}

/** 空框按 ↑ 撤回排队消息的回执决策：仅撤回确认成功（done）才填回输入框；failed 已由 trackOp 提示 */
export function decideQueuedRecallOutcome(phase: StopOutcomePhase, detail = ''): QueuedRecallDecision {
  if (phase === 'done') return { shouldFill: true };
  if (phase === 'unsent') {
    return { shouldFill: false, toastKind: 'error', notice: detail || '撤回请求没发出去' };
  }
  if (phase === 'timeout') {
    return {
      shouldFill: false,
      toastKind: 'message',
      notice: '等 Covey 确认：撤回排队请求留在发件箱里，确认后再编辑',
    };
  }
  return { shouldFill: false };
}

export interface ResendPlan {
  targetTopicKey: string;
  room: boolean;
  targetRoom?: string;
  fromActivity?: boolean;
  delivery?: SayDelivery;
  mode: 'new' | 'queue' | 'steer';
  payload: SayPayload;
  files: SayFile[];
  reuseImages: string[];
  to?: string[];
  integrator?: string;
  quote?: SayQuote;
  rawText?: string;
}

/** 构造失败气泡的重发计划：完整保留原房间、原目标话题、点名、汇总方与引用，并据实判断本次重发是新一轮、排队还是补充 */
export function buildResendPlan(
  p: Pending,
  ctx: {
    viewTopicKey: string;
    inRoom: boolean;
    roomLead: boolean;
    running: boolean;
    stopping: boolean;
    queuedNow: boolean;
    queuedJobsCount: number;
    canQueueSend: boolean;
  },
): ResendPlan | null {
  const files: SayFile[] = (p.files ?? [])
    .filter((f: PendingFile): f is PendingFile & { id: string; size: number } => Boolean(f.id && f.size && f.size > 0))
    .map((f) => ({ id: f.id, name: f.name, mime: f.mime, size: f.size }));
  const reuseImages: string[] = p.reuseImages ? [...p.reuseImages] : [];
  const text: string = p.text.trim();
  if (!text && !files.length && !reuseImages.length) return null;

  const targetTopicKey: string = (p.targetTopicKey || ctx.viewTopicKey).trim();
  const room: boolean = p.room !== undefined ? p.room : ctx.inRoom;
  const to: string[] | undefined = p.to?.length ? [...p.to] : undefined;
  const integrator: string | undefined = p.integrator?.trim() || undefined;
  const quote: SayQuote | undefined = p.quote ? { ...p.quote } : undefined;
  const isDirectHere: boolean = targetTopicKey === ctx.viewTopicKey
    && (!to?.length || (ctx.roomLead && to.length === 1 && to[0] === ctx.viewTopicKey))
    && !integrator
    && !quote?.collab;
  const busyHere: boolean = ctx.running || ctx.stopping || ctx.queuedNow || ctx.queuedJobsCount > 0;
  const canQueueThis: boolean = ctx.canQueueSend && isDirectHere;
  const delivery: SayDelivery | undefined = canQueueThis && busyHere ? 'queue' : undefined;
  const mode: 'new' | 'queue' | 'steer' = delivery === 'queue'
    ? 'queue'
    : (busyHere && isDirectHere && !canQueueThis ? 'steer' : 'new');

  const targetRoom: string | undefined = p.targetRoom?.trim() || undefined;
  const fromActivity: boolean = p.fromActivity === true;
  const payload: SayPayload = {
    text,
    ...(room ? { room: true } : {}),
    ...(targetRoom ? { target_room: targetRoom } : {}),
    ...(fromActivity ? { from_activity: true } : {}),
    ...(files.length ? { files } : {}),
    ...(reuseImages.length ? { reuse_images: reuseImages } : {}),
    ...(to?.length ? { to } : {}),
    ...(integrator ? { integrator } : {}),
    ...(quote ? { quote } : {}),
    ...(delivery === 'queue' ? { delivery: 'queue' } : {}),
  };

  return {
    targetTopicKey,
    room,
    ...(targetRoom ? { targetRoom } : {}),
    ...(fromActivity ? { fromActivity: true } : {}),
    ...(delivery ? { delivery } : {}),
    mode,
    payload,
    files,
    reuseImages,
    ...(to?.length ? { to } : {}),
    ...(integrator ? { integrator } : {}),
    ...(quote ? { quote } : {}),
    ...(p.rawText ? { rawText: p.rawText } : {}),
  };
}

/** 将回填文字合入现有草稿：空草稿直接填入，已有其他草稿时前置拼接绝不静默丢字 */
export function mergeRecallIntoDraft(currentDraft: string, recalledText: string): string {
  const cur: string = currentDraft.trim();
  const next: string = recalledText.trim();
  if (!next) return currentDraft;
  if (!cur || cur === next) return next;
  return `${next}\n\n${currentDraft}`;
}

/** 按原话题将撤回正文合入草稿存储并立即落盘（防离页、切话题、刷新或超时后丢原文） */
export function persistRecalledDraftToTopic(
  originTopic: string,
  text: string,
  store: { getDraft: (k: string) => string; setDraft: (k: string, v: string) => void; flushDrafts?: () => void },
): { merged: string; changed: boolean } {
  const cleanTopic: string = originTopic.trim();
  if (!cleanTopic || !text.trim()) return { merged: '', changed: false };
  const cur: string = store.getDraft(cleanTopic);
  const merged: string = mergeRecallIntoDraft(cur, text);
  const changed: boolean = merged !== cur;
  if (changed) {
    store.setDraft(cleanTopic, merged);
    store.flushDrafts?.();
  }
  return { merged, changed };
}

/** 扫描 pendingOps 中已确认 done 且带 recallText 的 queue_drop 操作，幂等回填至原话题草稿 */
export function flushDoneQueueDropRecalls(
  opsStore: Pick<PendingOpsStore, 'all' | 'patch'>,
  draftStore: { getDraft: (k: string) => string; setDraft: (k: string, v: string) => void; flushDrafts?: () => void },
): { opId: string; topicKey: string; merged: string }[] {
  const applied: { opId: string; topicKey: string; merged: string }[] = [];
  for (const op of opsStore.all()) {
    if (op.phase !== 'done' || op.recallApplied || !op.topicKey) continue;
    if (op.intent.type !== 'queue_drop' || !op.intent.recallText) continue;
    const text: string = op.intent.recallText;
    const topicKey: string = op.topicKey;
    opsStore.patch(op.opId, { recallApplied: true });
    const res = persistRecalledDraftToTopic(topicKey, text, draftStore);
    applied.push({ opId: op.opId, topicKey, merged: res.merged });
  }
  return applied;
}

/**
 * 为多图撤回构建图片 id -> 本地预览图地址映射表：
 * - 优先按 LocalImage.id 精确匹配；
 * - 若本地图保存的是上传阶段临时 id，仅当单条 owner 轮次的本地图数量与该轮原 sent 图片总数严格相等时按原位对齐（保留 gone 占位不串位）；
 * - 无法确认对应关系时不盲填，交由附件小卡的 ReuseThumbImg 按图片 id 精确加载。
 */
export function buildLocalImageSrcById(
  ownerImageMaps: readonly OwnerTurnImageMap[] | undefined,
  getLocal: (turnKey: string) => readonly { id: string; src: string }[],
): Record<string, string> {
  const map: Record<string, string> = {};
  for (const entry of ownerImageMaps ?? []) {
    const locals = getLocal(entry.turnKey);
    if (!locals.length) continue;
    const validIds = new Set<string>();
    for (const im of entry.sentImages) {
      if (im.gone) continue;
      const id: string = im.id.trim().toLowerCase();
      if (id) validIds.add(id);
    }
    for (const loc of locals) {
      const id: string = loc.id.trim().toLowerCase();
      if (id && loc.src && validIds.has(id)) {
        map[id] = loc.src;
      }
    }
    if (locals.length === entry.sentImages.length) {
      for (let i = 0; i < entry.sentImages.length; i += 1) {
        const im = entry.sentImages[i];
        if (im.gone) continue;
        const id: string = im.id.trim().toLowerCase();
        const src: string = locals[i]?.src ?? '';
        if (id && src && !map[id]) map[id] = src;
      }
    }
  }
  return map;
}

export interface RestoreAttachmentsFeedback {
  keepFailedBubble: boolean;
  limitNotice?: string;
}

/** 根据附件放回结果决定是否保留失败气泡并生成超限提示，防止超上限时悄悄截断丢附件 */
export function planRestoreAttachmentsFeedback(
  res: { added: number; skippedLimit: number },
  opts: { maxFiles: number; source: RecallDraft['source'] },
): RestoreAttachmentsFeedback {
  if (res.skippedLimit <= 0) return { keepFailedBubble: false };
  const isFailed: boolean = opts.source === 'failed';
  const tail: string = isFailed ? '，原失败消息已保留' : '';
  const limitNotice: string = res.added > 0
    ? `输入框最多 ${opts.maxFiles} 个附件，已放回 ${res.added} 个，另有 ${res.skippedLimit} 个未放入${tail}`
    : `输入框附件已满（最多 ${opts.maxFiles} 个），${res.skippedLimit} 个附件未能放回${tail}`;
  return { keepFailedBubble: isFailed, limitNotice };
}
