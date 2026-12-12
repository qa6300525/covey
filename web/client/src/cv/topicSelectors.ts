/**
 * 全站唯一的话题与专项视图选择器（看板、侧栏、专项页、话题列表、⌘K、搜索页、简报、报告统一从这里取态）：
 * - 底层直读 Bridge 派生的 topic.view（无 view 的旧快照由 shared/topicView.ts 按完全一致的四项口径回退）；
 * - 统一叠加实时 open 问题与冷启离线快照保护（live=false 时不误报卡住）；
 * - 所有视图层文件不得绕过本选择器直接比较 topic.state / topic.status / topic.unseen / project.status。
 */
import type {
  DeliveryLayer,
  DeliveryState,
  QuestionView,
  SnapshotProject,
  SnapshotResponse,
  SnapshotTopic,
  TopicViewGroup,
  TurnView,
} from '@shared/api.interface';
import {
  isAnsweredQuestion,
  isDoneTurn,
  isEndedTurn,
  isFailedTurn,
  isHeldQuestion,
  isManualStoppedTurn,
  isOpenQuestion,
  isRunningTurnStatus,
  isStuckTurn,
  isWaitingTurn,
  resolveProjectStatus,
  resolveTopicView,
  type DerivedTopicView,
  type ResolvedProjectStatus,
  type TopicViewInput,
} from '@shared/topicView';
import { STATES, type ToneKey } from './look.gen';
import { byNumberDesc, byRecent } from './lib';

export {
  isAnsweredQuestion,
  isDoneTurn,
  isEndedTurn,
  isFailedTurn,
  isHeldQuestion,
  isManualStoppedTurn,
  isOpenQuestion,
  isRunningTurnStatus,
  isRunningTurnStatus as isRunningTurn,
  isStuckTurn,
  isWaitingTurn,
  type ResolvedProjectStatus,
};

export interface TopicSelectOptions {
  /** 当前仍开着的问题所属话题集合（openQuestionKeys(snap)） */
  qKeys?: ReadonlySet<string>;
  /** 明确停住且压在要你处理上的话题集合（可选；传入时直接采信） */
  stoppedKeys?: ReadonlySet<string>;
  /** 无 board 旧数据判停住窗用的当前时刻（秒） */
  now?: number;
  /** 线上实时快照是否已到达；false 时 stuck 临时折为 running，避免冷启缓存误报卡住 */
  live?: boolean;
}

export interface SelectedTopicView {
  tone: ToneKey;
  rawTone: ToneKey;
  word: string;
  group: TopicViewGroup;
  pressing: boolean;
  live: boolean;
  waiting: boolean;
  stopped: boolean;
  stuck: boolean;
  /** 是否计入「在做」（含 running、queued，以及缓存态下的 stuck 和负责人在跑/排队） */
  doing: boolean;
  queued: boolean;
  /** 是否属于「有结果没看」：仅正常做完未读，停住且未读恒为 false；专项负责人代表整个专项（子话题做完没看），
   *  它自己在跑或等你也算 */
  unreadResult: boolean;
  cancelled: boolean;
  finished: boolean;
  sortKey: number;
}

/** 唯一 open 问题集合提取口（过滤掉 answered / closed / held） */
export function openQuestionKeys(snap: Pick<SnapshotResponse, 'questions'> | null | undefined): Set<string> {
  const keys = new Set<string>();
  for (const q of snap?.questions ?? []) {
    if (isOpenQuestion(q)) keys.add(q.topic_key);
  }
  return keys;
}

/** 唯一 open 问题映射提取口 */
export function openQuestionMap(snap: Pick<SnapshotResponse, 'questions'> | null | undefined): Map<string, QuestionView> {
  const by = new Map<string, QuestionView>();
  for (const q of snap?.questions ?? []) {
    if (isOpenQuestion(q)) by.set(q.topic_key, q);
  }
  return by;
}

/** 解析单条话题的统一视图（全站唯一读口） */
export function selectTopicView(t: TopicViewInput, opts: TopicSelectOptions = {}): SelectedTopicView {
  const hasOpen: boolean = Boolean(t.key && opts.qKeys?.has(t.key));
  const resolved: DerivedTopicView = resolveTopicView(t, {
    hasOpenQuestion: hasOpen,
    now: opts.now,
    live: opts.live,
  });
  let tone: ToneKey = resolved.tone as ToneKey;
  let group: TopicViewGroup = resolved.group;
  let pressing: boolean = resolved.pressing;
  let live: boolean = resolved.live;
  if (opts.stoppedKeys && t.key && opts.stoppedKeys.has(t.key) && tone !== 'waiting') {
    tone = 'stopped';
    group = 'act';
    pressing = true;
    live = true;
  }
  const waiting: boolean = tone === 'waiting';
  const stopped: boolean = tone === 'stopped' && group === 'act';
  const stuck: boolean = tone === 'stuck' && group === 'act';
  const doing: boolean = group === 'running';
  const queued: boolean = tone === 'queued';
  const unreadResult: boolean = resolved.unread_result && (t.kind === 'lead' || (!waiting && !stopped && !stuck && !doing));
  return {
    tone,
    rawTone: resolved.raw_tone as ToneKey,
    word: STATES[tone].word,
    group,
    pressing,
    live,
    waiting,
    stopped,
    stuck,
    doing,
    queued,
    unreadResult,
    cancelled: tone === 'cancelled',
    finished: tone === 'done' || tone === 'result',
    sortKey: resolved.sort_key,
  };
}

/** 解析专项自身状态（替代各视图直接枚举中文 status） */
export function selectProjectStatus(p: Pick<SnapshotProject, 'status'> & { status_reason?: string }): ResolvedProjectStatus {
  return resolveProjectStatus(p);
}

/** 专项负责人或管家的活跃态（等待、在做含排队、活跃、展示态）。
 *  负责人等你时专项照样在推进：waiting 和 running 同时为真，既算要你处理也算在做（docs/web.md「统一派生视图」）；管家等你只算 waiting */
export interface RoleActivity {
  waiting: boolean;
  running: boolean;
  live: boolean;
  tone: ToneKey;
  word: string;
}

export function selectRoleActivity(
  roleTopic: SnapshotTopic | undefined,
  opts: TopicSelectOptions = {},
): RoleActivity {
  if (!roleTopic) {
    return { waiting: false, running: false, live: false, tone: 'idle', word: STATES.idle.word };
  }
  const v: SelectedTopicView = selectTopicView(roleTopic, opts);
  const waiting: boolean = v.waiting;
  const running: boolean = isLeadTopic(roleTopic) ? waiting || v.doing : !waiting && v.doing;
  return {
    waiting,
    running,
    live: waiting || running,
    tone: v.tone,
    word: v.word,
  };
}

/** 运行中话题的本轮稳定开始时刻（正有限秒数）：优先取 running.started_at，其次排队首条任务入队时刻，绝不回落到心跳 updated_at */
export function runningStartedAt(
  t: Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs'>>,
): number | null {
  const started: number | null | undefined = t.running?.started_at;
  if (typeof started === 'number' && Number.isFinite(started) && started > 0) return started;
  const queuedAt: number | null | undefined = t.queued_jobs?.[0]?.created_at;
  if (typeof queuedAt === 'number' && Number.isFinite(queuedAt) && queuedAt > 0) return queuedAt;
  return null;
}

/** 判定话题是否处于运行中（在做 / 排队 / 可能卡住）：这类话题的 updated_at 会随工具步骤与心跳持续刷新，排序不得读取它 */
export function isTopicInFlight(t: TopicViewInput, opts: TopicSelectOptions = {}): boolean {
  const v: SelectedTopicView = selectTopicView(t, opts);
  return v.doing || v.stuck;
}

/** 同为运行中（在做 / 排队 / 可能卡住）话题的稳定比较器（满足严格弱序传递性）：
 *  缺失本轮开始时刻的新起任务排前（避免同步到 started_at 后向后跳位），均具备时按本轮开始时刻倒序，同刻或均缺失时按 T 号倒序 + key */
export function compareRunningTopics(
  a: Pick<SnapshotTopic, 'key' | 'number'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs'>>,
  b: Pick<SnapshotTopic, 'key' | 'number'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs'>>,
): number {
  const sa: number | null = runningStartedAt(a);
  const sb: number | null = runningStartedAt(b);
  if ((sa !== null) !== (sb !== null)) return sa !== null ? 1 : -1;
  if (sa !== null && sb !== null && sb !== sa) return sb - sa;
  return byNumberDesc(a, b);
}

/** 全站「在做」列表：含普通话题（running / queued / 缓存态 stuck）以及在跑、排队或等你的专项负责人；排除管家、停住和等你的普通话题 */
export function selectRunningTopics(
  snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  opts: TopicSelectOptions = {},
): SnapshotTopic[] {
  const qKeys: ReadonlySet<string> = opts.qKeys ?? openQuestionKeys(snap);
  const merged: TopicSelectOptions = { ...opts, qKeys };
  const list: SnapshotTopic[] = [];
  for (const t of snap.topics) {
    if (t.kind === 'butler') continue;
    const v: SelectedTopicView = selectTopicView(t, merged);
    if (v.stopped) continue;
    if (v.waiting ? isLeadTopic(t) : v.doing) list.push(t);
  }
  return list.sort((a: SnapshotTopic, b: SnapshotTopic) => {
    const ka: number = a.kind === 'lead' ? 1 : 0;
    const kb: number = b.kind === 'lead' ? 1 : 0;
    if (ka !== kb) return ka - kb;
    return compareRunningTopics(a, b);
  });
}

/** 全站「有结果没看」列表：正常做完且未读的普通话题，加上有子话题做完没看的专项（按专项合并成负责人一条，点开进专项页）；
 *  失败或停住且未读绝不进入 */
export function selectUnreadResults(
  snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  opts: TopicSelectOptions = {},
): SnapshotTopic[] {
  const qKeys: ReadonlySet<string> = opts.qKeys ?? openQuestionKeys(snap);
  const merged: TopicSelectOptions = { ...opts, qKeys };
  return snap.topics
    .filter((t: SnapshotTopic) => (t.kind === 'topic' || t.kind === 'lead') && selectTopicView(t, merged).unreadResult)
    .sort(byRecent);
}

/** 单个话题在列表中的活跃判定（等你、停住了、可能卡住、在做含排队、有结果未读；排除已撤出看板的旧停住） */
export function selectIsLiveTopic(t: SnapshotTopic, opts: TopicSelectOptions = {}): boolean {
  return selectTopicView(t, opts).live;
}

/** 稳定的活跃时间（供「最近活动」等时间混排复用，绝不将运行中话题回落到心跳 updated_at）：
 *  - 在做 / 排队 / 可能卡住：优先本轮稳定开始时刻，其次话题首次开工时刻 started_at，仍缺失返回 0；
 *  - 非运行态（等你 / 停住 / 有结果 / 做完 / 已停止 / 空闲）：返回真实 updated_at，跑完或等你时自然上浮。 */
export function selectTopicActivityAt(
  t: TopicViewInput & Pick<SnapshotTopic, 'updated_at'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs' | 'started_at'>>,
  opts: TopicSelectOptions = {},
): number {
  const v: SelectedTopicView = selectTopicView(t, opts);
  if (v.doing || v.stuck) {
    const started: number | null = runningStartedAt(t);
    if (started !== null) return started;
    const first: number | null | undefined = t.started_at;
    if (typeof first === 'number' && Number.isFinite(first) && first > 0) return first;
    return 0;
  }
  return t.updated_at;
}

/** 按稳定活跃时间倒序比较两条话题（纯时间排位，运行中话题不随心跳抖动，跑完或等你自然上浮） */
export function compareTopicsByRecent(
  a: TopicViewInput & Pick<SnapshotTopic, 'key' | 'number' | 'updated_at'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs' | 'started_at'>>,
  b: TopicViewInput & Pick<SnapshotTopic, 'key' | 'number' | 'updated_at'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs' | 'started_at'>>,
  opts: TopicSelectOptions = {},
): number {
  return selectTopicActivityAt(b, opts) - selectTopicActivityAt(a, opts) || byNumberDesc(a, b);
}

/** 按统一视图 sortKey 分档并稳定定序（供专项一览页与搜索索引复用：运行态同档走 compareRunningTopics，非运行态按 updated_at 倒序） */
export function compareTopicsByViewStatus(
  a: TopicViewInput & Pick<SnapshotTopic, 'key' | 'number' | 'updated_at'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs' | 'started_at'>>,
  b: TopicViewInput & Pick<SnapshotTopic, 'key' | 'number' | 'updated_at'> & Partial<Pick<SnapshotTopic, 'running' | 'queued_jobs' | 'started_at'>>,
  opts: TopicSelectOptions = {},
): number {
  const va: SelectedTopicView = selectTopicView(a, opts);
  const vb: SelectedTopicView = selectTopicView(b, opts);
  if (va.sortKey !== vb.sortKey) return va.sortKey - vb.sortKey;
  if ((va.doing || va.stuck) && (vb.doing || vb.stuck)) return compareRunningTopics(a, b);
  return b.updated_at - a.updated_at || byNumberDesc(a, b);
}

/** 供专项与群聊汇总排序用的单条话题稳定时刻：运行中（在做 / 排队 / 可能卡住）返回 0，其余返回真实 updated_at */
export function selectTopicSteadyAt(
  t: TopicViewInput & Pick<SnapshotTopic, 'updated_at'>,
  opts: TopicSelectOptions = {},
): number {
  return isTopicInFlight(t, opts) ? 0 : t.updated_at;
}

/** 活跃专项稳定排序时刻：屏蔽运行中（在做 / 排队 / 可能卡住）的负责人与子话题心跳 updated_at；
 *  专项仍有运行中成员且未护栏停住时，也不使用会随负责人工具调用或后台唤醒刷新的 p.updated_at，
 *  仅在子话题或负责人真正结束、等你、停住、护栏暂停或新开专项时自然变序。 */
export function selectProjectSteadyAt(
  p: Pick<SnapshotProject, 'updated_at' | 'status' | 'status_reason'> & { started_at?: number | null },
  lead: SnapshotTopic | undefined,
  own: readonly SnapshotTopic[],
  opts: TopicSelectOptions = {},
): number {
  const hasRunningMember: boolean = (lead ? isTopicInFlight(lead, opts) : false)
    || own.some((t: SnapshotTopic) => isTopicInFlight(t, opts));
  const st: ResolvedProjectStatus = selectProjectStatus(p);
  const started: number = typeof p.started_at === 'number' && Number.isFinite(p.started_at) && p.started_at > 0 ? p.started_at : 0;
  const projAt: number = typeof p.updated_at === 'number' && Number.isFinite(p.updated_at) && p.updated_at > 0 ? p.updated_at : 0;
  let best: number = st.halted || !hasRunningMember ? Math.max(started, projAt) : started;
  if (lead) best = Math.max(best, selectTopicSteadyAt(lead, opts));
  for (const t of own) best = Math.max(best, selectTopicSteadyAt(t, opts));
  return best;
}

/** 判断某条最新轮是否处于运行中或手动停止，用于避免把半截话或手动停止话当成最终结论 */
export function selectLatestIsFinal(t: Pick<SnapshotTopic, 'latest_role' | 'latest_status'>): boolean {
  if (t.latest_role === 'owner') return false;
  if (t.latest_status === 'running') return false;
  if (isManualStoppedTurn(t.latest_status)) return false;
  return true;
}

/** 检查表/动作外层的状态判断（供简报复用） */
export const isDroppedAction = (a: { state?: string }): boolean => a.state === 'dropped';
export const isOpenProposal = (p: { state?: string }): boolean => p.state === 'open';
export const isActiveChecklist = (it: { state?: string }): boolean => it.state !== 'dropped';
export const isDoneChecklist = (it: { state?: string }): boolean => it.state === 'done';
export const isBlockedChecklist = (it: { state?: string }): boolean => it.state === 'blocked';
export const isDroppedChecklist = (it: { state?: string }): boolean => it.state === 'dropped';

/** 话题/轮次角色判断（统一收口，视图层不再直接比对 .kind === 'lead'） */
export const isLeadTopic = (t: { kind?: string } | null | undefined): boolean => t?.kind === 'lead';
export const isButlerTopic = (t: { kind?: string } | null | undefined): boolean => t?.kind === 'butler';
export const isOrdinaryTopic = (t: { kind?: string } | null | undefined): boolean => !t?.kind || t.kind === 'topic';

/** 发件箱操作回执状态判断（区分于话题/问题 state） */
export const isOutboxDone = (o: { state?: string } | null | undefined): boolean => o?.state === 'done';
export const isOutboxFailed = (o: { state?: string } | null | undefined): boolean => o?.state === 'failed';

/** 停住的话题是否仍在看板上要你处理（优先读 Bridge 派生 view，无 view 或滞后快照回退 board） */
export function selectStopPressing(t: TopicViewInput | null | undefined): boolean {
  if (!t) return true;
  if (t.view && (t.view.tone === 'stopped' || t.view.raw_tone === 'stopped')) {
    return t.view.pressing;
  }
  return typeof t.board === 'string' ? t.board === 'stopped' : true;
}

/** 话题页运行态单一判定：轮次就绪后一律以 turns 中的真实运行轮为准；首帧轮次未到时回退 selectTopicView */
export function resolveTopicRunning(opts: {
  turnsReady: boolean;
  turns: readonly Pick<TurnView, 'role' | 'status' | 'topic_key'>[];
  topicKey?: string;
  snapTopic?: TopicViewInput;
  qKeys?: ReadonlySet<string>;
}): boolean {
  if (opts.turnsReady) {
    return opts.turns.some(
      (t) => isRunningTurnStatus(t) && (!opts.topicKey || !t.topic_key || t.topic_key === opts.topicKey),
    );
  }
  if (!opts.snapTopic) return false;
  const v: SelectedTopicView = selectTopicView(opts.snapTopic, { qKeys: opts.qKeys });
  return v.doing || v.stuck;
}

/** 话题页头状态胶囊色调：基于统一选择器并结合 turns 真实运行态收敛，不再直接读原料 tone/unseen/board */
export function resolveTopicHeadTone(opts: {
  topic: TopicViewInput;
  baseTone?: ToneKey;
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  pressing?: boolean;
  lastStatus?: string;
  snapLive: boolean;
  qKeys?: ReadonlySet<string>;
}): ToneKey {
  const view: SelectedTopicView = selectTopicView(opts.topic, { qKeys: opts.qKeys, live: opts.snapLive });
  const baseTone: ToneKey = opts.baseTone ?? view.tone;
  const pressing: boolean = opts.pressing ?? selectStopPressing(opts.topic);
  const baseLiveRun: boolean = baseTone === 'running' || baseTone === 'stuck';
  if (opts.turnsReady && opts.running && !baseLiveRun) {
    return 'running';
  }
  if (opts.turnsReady && !opts.running && baseLiveRun) {
    if (opts.failed) return pressing ? 'stopped' : 'cancelled';
    if (isManualStoppedTurn(opts.lastStatus)) return 'cancelled';
    if (isWaitingTurn(opts.lastStatus)) return 'waiting';
    if (isDoneTurn(opts.lastStatus)) return view.unreadResult || opts.topic.unseen === true ? 'result' : 'done';
    return 'idle';
  }
  const resolved: ToneKey = opts.failed && !opts.running && !view.waiting
    ? (pressing ? 'stopped' : 'cancelled')
    : baseTone;
  return !opts.snapLive && resolved === 'stuck' ? 'running' : resolved;
}

/* ---- 结果收件箱三层分层与交付阶段选择器（消费 SnapshotTopic.delivery_state，不动底层四态与未读计数） ---- */

/** 行内交付阶段小标签色阶：橙色严格只给等你与可能卡住（UI 规范），上线停住用红、已生效用绿、在途用蓝、外仓待部署用灰 */
export type DeliveryChipTone = 'ok' | 'brand' | 'err' | 'neutral';

export interface SelectedDeliveryView {
  /** 后端是否明确带了 delivery_state（为 false 时不硬猜已生效，整份快照缺失则保持平铺） */
  hasDeliveryState: boolean;
  layer: DeliveryLayer | null;
  layerLabel: string;
  kind: 'doc' | 'code' | null;
  stage: string;
  phase: string;
  detail: string;
  measured: boolean | undefined;
  held: boolean;
  phaseTone: DeliveryChipTone;
  tip: string;
  /** 是否归入结果区的「排队上线中」分区 */
  isShipping: boolean;
  /** 是否归入结果区的「已生效可用」分区（仅当存在 delivery_state 且 layer 为 live 时为真） */
  isLive: boolean;
}

const DELIVERY_LAYER_LABELS: Record<DeliveryLayer, string> = {
  decide: '待拍板',
  error: '报错停住',
  live: '已生效可用',
  shipping: '排队上线中',
};

function normalizeDeliveryLayer(raw: string | undefined): DeliveryLayer | null {
  if (raw === 'decide' || raw === 'error' || raw === 'live' || raw === 'shipping') return raw;
  return null;
}

function layerFromTone(tone: ToneKey | undefined): DeliveryLayer | null {
  if (tone === 'waiting') return 'decide';
  if (tone === 'stopped' || tone === 'stuck') return 'error';
  if (tone === 'result' || tone === 'done') return 'live';
  return null;
}

function deliveryTipOf(ds: DeliveryState, phase: string, layerLabel: string): string {
  const parts: string[] = [];
  const head: string = phase || layerLabel;
  if (head) parts.push(head);
  const detail: string = ds.detail?.trim() ?? '';
  if (detail && detail !== head) parts.push(detail);
  if (ds.measured === false) parts.push('按话题自述，非本机实测');
  else if (ds.measured === true && ds.kind === 'code') parts.push('本机实测');
  if (ds.commits && ds.commits.length > 0) {
    const shorts: string = ds.commits.map((c: string) => c.slice(0, 7)).join('、');
    const total: number = ds.commits.length + (ds.commits_more ?? 0);
    parts.push(ds.commits_more && ds.commits_more > 0 ? `提交 ${shorts} 等 ${total} 个` : `提交 ${shorts}`);
  }
  return parts.join(' · ');
}

/** 解析单个 delivery_state 对象为统一展示模型（看板、右栏最近交付、手机消息页与话题列表共用） */
export function selectDeliveryState(
  ds: DeliveryState | null | undefined,
  fallbackTone?: ToneKey,
): SelectedDeliveryView {
  if (!ds) {
    const fallbackLayer: DeliveryLayer | null = layerFromTone(fallbackTone);
    return {
      hasDeliveryState: false,
      layer: fallbackLayer,
      layerLabel: fallbackLayer ? DELIVERY_LAYER_LABELS[fallbackLayer] : '',
      kind: null,
      stage: '',
      phase: '',
      detail: '',
      measured: undefined,
      held: false,
      phaseTone: 'neutral',
      tip: '',
      isShipping: false,
      isLive: false,
    };
  }
  const layer: DeliveryLayer | null = normalizeDeliveryLayer(ds.layer) ?? layerFromTone(fallbackTone);
  const layerLabel: string = ds.label?.trim() || (layer ? DELIVERY_LAYER_LABELS[layer] : '');
  const kind: 'doc' | 'code' | null = ds.kind === 'doc' || ds.kind === 'code' ? ds.kind : null;
  const stage: string = ds.stage?.trim() ?? '';
  const held: boolean = ds.held === true || stage === 'held';
  const rawPhase: string = ds.phase?.trim() ?? '';
  const phase: string = rawPhase || (layer === 'shipping' ? (held ? '自动上线停住' : '排队上线中') : '');
  let phaseTone: DeliveryChipTone = 'neutral';
  if (held) phaseTone = 'err';
  else if (stage === 'live' || stage === 'claimed' || (layer === 'live' && Boolean(phase))) phaseTone = 'ok';
  else if (stage === 'committed') phaseTone = 'neutral';
  else if (phase) phaseTone = 'brand';
  const isShipping: boolean = layer === 'shipping';
  const isLive: boolean = layer === 'live';
  return {
    hasDeliveryState: true,
    layer,
    layerLabel,
    kind,
    stage,
    phase,
    detail: ds.detail?.trim() ?? '',
    measured: typeof ds.measured === 'boolean' ? ds.measured : undefined,
    held,
    phaseTone,
    tip: deliveryTipOf(ds, phase, layerLabel),
    isShipping,
    isLive,
  };
}

/** 解析话题（或专项负责人代表的已做完子话题）的交付展示态 */
export function selectTopicDelivery(
  t: Pick<SnapshotTopic, 'delivery_state'> | null | undefined,
  opts: { fallbackTopic?: Pick<SnapshotTopic, 'delivery_state'> | null; tone?: ToneKey } = {},
): SelectedDeliveryView {
  return selectDeliveryState(t?.delivery_state ?? opts.fallbackTopic?.delivery_state, opts.tone);
}

export interface PartitionedResults<T> {
  live: T[];
  shipping: T[];
  /** 未带 delivery_state（旧后端、超 3 天不再跟踪或尚未量出）的结果，不硬猜归入已生效可用 */
  other: T[];
  heldCount: number;
  /** 是否存在任意一条带 delivery_state 的结果（为 false 时前端照旧平铺不分组） */
  hasAnyDeliveryState: boolean;
}

/** 将「有结果」列表按交付状态拆成「已生效可用」「排队上线中」与未标注的「其余结果」；
 *  排队组内稳定将 held 停住项排到最前，避免截断时标题写停住却把停住项收进“还有 N 条”。 */
export function partitionResultTopics<T>(
  items: readonly T[],
  deliveryOf: (item: T) => SelectedDeliveryView,
): PartitionedResults<T> {
  const live: T[] = [];
  const shippingHeld: T[] = [];
  const shippingNormal: T[] = [];
  const other: T[] = [];
  for (const item of items) {
    const dv: SelectedDeliveryView = deliveryOf(item);
    if (dv.hasDeliveryState && dv.isShipping) {
      if (dv.held) shippingHeld.push(item);
      else shippingNormal.push(item);
    } else if (dv.hasDeliveryState && dv.isLive) {
      live.push(item);
    } else {
      other.push(item);
    }
  }
  const shipping: T[] = [...shippingHeld, ...shippingNormal];
  return {
    live,
    shipping,
    other,
    heldCount: shippingHeld.length,
    hasAnyDeliveryState: live.length > 0 || shipping.length > 0,
  };
}

function allocateFairCaps(lengths: readonly number[], cap: number): number[] {
  const caps: number[] = lengths.map(() => 0);
  let remaining: number = Math.max(0, cap);
  let active: number[] = lengths.map((len: number, idx: number) => (len > 0 ? idx : -1)).filter((idx: number) => idx >= 0);
  while (remaining > 0 && active.length > 0) {
    const share: number = Math.floor(remaining / active.length);
    if (share === 0) {
      for (const idx of active) {
        if (remaining <= 0) break;
        if (caps[idx] < lengths[idx]) {
          caps[idx] += 1;
          remaining -= 1;
        }
      }
      break;
    }
    let progressed = false;
    const nextActive: number[] = [];
    for (const idx of active) {
      const room: number = lengths[idx] - caps[idx];
      const give: number = Math.min(room, share);
      if (give > 0) {
        caps[idx] += give;
        remaining -= give;
        progressed = true;
      }
      if (caps[idx] < lengths[idx]) nextActive.push(idx);
    }
    if (!progressed) break;
    active = nextActive;
  }
  return caps;
}

/** 看板「有结果没看」超上限时的多区均衡保底切分：总数未超全列；超限时各非空区均保底不被单侧挤空 */
export function sliceBoardResults<T>(
  live: readonly T[],
  shipping: readonly T[],
  cap: number,
  other: readonly T[] = [],
): { live: T[]; shipping: T[]; other: T[]; hidden: number } {
  const total: number = live.length + shipping.length + other.length;
  if (total <= cap) {
    return { live: [...live], shipping: [...shipping], other: [...other], hidden: 0 };
  }
  const [liveCap, shippingCap, otherCap] = allocateFairCaps([live.length, shipping.length, other.length], cap);
  return {
    live: live.slice(0, liveCap),
    shipping: shipping.slice(0, shippingCap),
    other: other.slice(0, otherCap),
    hidden: total - (liveCap + shippingCap + otherCap),
  };
}
