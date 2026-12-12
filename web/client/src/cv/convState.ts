/**
 * 三类房间（管家大厅、专项负责人对话、普通话题）共用的运行态、停止态与底栏按钮纯状态机。
 * 零 DOM / React 依赖，供 Conversation / ButlerPage / Composer 与单测复用，确保单屏、分屏、页头与底部按钮严格单一真相源。
 */
import type { OutboxView, QueuedJobView, SnapshotTopic, TurnView } from '@shared/api.interface';
import { isOpenQuestion, isRunningTurn, resolveTopicRunning, selectTopicView, type SelectedTopicView } from './topicSelectors';
import { runningTargetJobId } from './queuedState';

export type ConversationRoomKind = 'butler' | 'lead' | 'topic';

export type RoomTurnLike = Pick<TurnView, 'role' | 'status' | 'job_id' | 'topic_key' | 'stopping'> & {
  synth?: string;
};

/** 仅保留归属当前会话主角的真实轮次，剔除大厅/专项时间线混排的其他负责人、子话题与合成行 */
export function filterOwnTurns<T extends Pick<TurnView, 'topic_key'> & { synth?: string }>(
  turns: readonly T[],
  topicKey: string,
  isRoom: boolean,
): T[] {
  if (!isRoom) return turns.slice();
  return turns.filter((t: T) => !t.synth && t.topic_key === topicKey);
}

/** 合并会话自身发件与房间发件（按 op_id 去重，保留负责人自身的 stop/switch/recover 回执） */
export function mergeRoomOutbox(
  ownOutbox: readonly OutboxView[] | undefined,
  roomOutbox: readonly OutboxView[] | undefined,
): OutboxView[] {
  const mine: readonly OutboxView[] = ownOutbox ?? [];
  const room: readonly OutboxView[] = roomOutbox ?? [];
  if (!mine.length) return room.slice();
  if (!room.length) return mine.slice();
  const seen = new Set<string>(mine.map((o: OutboxView) => o.op_id));
  return [...mine, ...room.filter((o: OutboxView) => !seen.has(o.op_id))];
}

/** 只保留属于当前会话 topicKey 的发件记录，防止大厅/专项混排 outbox 跨话题误锁停止或混显回执 */
export function filterOwnOutbox(outbox: readonly OutboxView[], topicKey: string): OutboxView[] {
  if (!topicKey) return outbox.slice();
  return outbox.filter((o: OutboxView) => !o.topic_key || o.topic_key === topicKey);
}

/**
 * 这个会话主角自己的轮次（/api/topics/<key>）要不要拉、拉到的算不算实时数据。普通话题页一直拉；纯管家页和全部动态不拉，用房间轮次；
 * 负责人页只在用得上时拉：快照里有它开着的题、本页正在交回答（交卷期间快照叠加已经把题去掉），
 * 或本次挂载拉到的负责人轮次里还有这道题（following，见 ownAskFollowed）。
 * 负责人页挂载时另外先拉一次（Conversation 里的 leadProbed），那一次拉到之前缓存里的不算数。
 */
export function ownTurnsNeeded(o: { room: boolean; lead: boolean; answering: boolean; snapAsks: boolean; following: boolean }): boolean {
  if (!o.room) return true;
  return o.lead && (o.answering || o.snapAsks || o.following);
}

/**
 * 本次挂载后拉到的负责人轮次里还有这道题（开着的，或点过“不处理”还能撤销的）：负责人页接着拉，直到拉到的数据确认题没了。
 * 快照只列开着的题，能撤销的只有轮次接口有；交卷、撤销的操作收敛、快照还没跟上的那几帧，靠的也是这份。
 * 一直在拉，所以它不会冻住；其中开着的题若已被更新的快照判了过期，问题卡由 answeredElsewhere 藏掉。
 * 冷启从本地恢复、本次挂载还没拉过的不算。
 */
export function ownAskFollowed(q: {
  data: { question?: { state?: string | null; restorable?: boolean } | null } | undefined;
  isPlaceholderData: boolean;
  isFetchedAfterMount: boolean;
}): boolean {
  const ask = q.data?.question;
  return q.isFetchedAfterMount && !q.isPlaceholderData && !!ask && (isOpenQuestion(ask) || !!ask.restorable);
}

/** 主角自己的轮次这一刻能当实时数据用的那份 */
export interface OwnTurnsLive<T> {
  /** 正在拉取时是 React Query 的数据（可能是占位）；不拉取时一律 undefined */
  data: T | undefined;
  /** 拉到了真的（不是快照头部做的占位） */
  ready: boolean;
}

/**
 * 不拉取时 React Query 照样把缓存里那份还回来：上次有题时取的，或冷启从本地恢复的。它不再刷新，
 * 拿它当实时数据，飞书上早答完的题、跑完的那一轮、清空了的排队会一直挂在页面上，所以不拉取就当没有。
 */
export function liveOwnTurns<T>(need: boolean, q: { data: T | undefined; isPlaceholderData: boolean }): OwnTurnsLive<T> {
  if (!need || q.data === undefined) return { data: undefined, ready: false };
  return { data: q.data, ready: !q.isPlaceholderData };
}

type OwnTurnsShape<Turn> = { turns: Turn[]; topic: Pick<SnapshotTopic, 'queued_jobs' | 'queued_total'> };

export interface OwnRuntime<Turn> {
  /** 主角自己的轮次是否已就绪（resolveRoomRuntimeState 的 ownTurnsReady） */
  ownTurnsReady: boolean;
  ownTurns: Turn[];
  queuedJobs: QueuedJobView[];
  queuedTotal: number | undefined;
}

const NO_TURNS: never[] = [];
const NO_QUEUED: QueuedJobView[] = [];

/**
 * 会话主角自己的轮次和排队从哪来：实时的自身轮次就绪时以它为准；负责人、纯管家没在拉（或还没到）时退回房间里属于自己的轮次，
 * 排队退回快照里的话题（负责人和管家的快照不剥排队字段）；全部动态没有单一主角。
 * turns 是普通话题页已经画出来的轮次（占位时为空），roomFetched 是房间轮次取到过（本次挂载或冷启前）。
 */
export function selectOwnRuntime<Turn extends Pick<TurnView, 'topic_key'> & { synth?: string }>(o: {
  kind: ConversationRoomKind;
  activity: boolean;
  own: OwnTurnsLive<OwnTurnsShape<Turn>>;
  turns: Turn[];
  roomTurns: readonly Turn[];
  roomFetched: boolean;
  topicKey: string;
  topic: Pick<SnapshotTopic, 'queued_jobs' | 'queued_total'> | undefined;
}): OwnRuntime<Turn> {
  if (o.activity) return { ownTurnsReady: false, ownTurns: NO_TURNS, queuedJobs: NO_QUEUED, queuedTotal: undefined };
  const live: OwnTurnsShape<Turn> | undefined = o.own.ready ? o.own.data : undefined;
  const queuedJobs: QueuedJobView[] = (live ? live.topic?.queued_jobs : o.topic?.queued_jobs) ?? NO_QUEUED;
  const queuedTotal: number | undefined = live ? live.topic?.queued_total : o.topic?.queued_total;
  if (o.kind === 'topic') return { ownTurnsReady: o.own.ready, ownTurns: o.turns, queuedJobs, queuedTotal };
  return {
    ownTurnsReady: o.own.ready || o.roomFetched,
    ownTurns: live ? live.turns : filterOwnTurns(o.roomTurns, o.topicKey, true),
    queuedJobs,
    queuedTotal,
  };
}

export interface RoomRuntimeInput {
  kind: ConversationRoomKind;
  topicKey: string;
  /** 本会话主角自己的真实轮次是否已就绪（就绪后以自身轮次为唯一真相源，不被滞后快照或混排房间轮次拖回） */
  ownTurnsReady: boolean;
  /** 已按主角隔离的自身轮次（普通话题为 tq.turns，负责人为 tq.turns，管家大厅为过滤后的管家轮次） */
  ownTurns: readonly RoomTurnLike[];
  /** 可选房间混排轮次：仅在 ownTurnsReady 尚未就绪时按 topicKey 临时查找正在运行的任务号 */
  roomTurns?: readonly RoomTurnLike[];
  topic: SnapshotTopic | undefined;
  qKeys?: ReadonlySet<string>;
  snapLive?: boolean;
  readonly?: boolean;
  /** 只读但 ops 显式允许停止（如外部直答话题）时，仍放行底部只读条上的停止动作 */
  allowReadonlyStop?: boolean;
  canStop?: boolean;
}

export interface RoomRuntimeState {
  /** 本会话主角自身是否正在运行模型 */
  running: boolean;
  /** 本会话主角轮次中是否存在运行中轮次（用于 LivePill 判定） */
  ownHasRunningTurn: boolean;
  /** 本会话主角是否处于仅排队状态（尚未开跑） */
  queuedNow: boolean;
  /** 底部是否允许展示停止钮并触发停止 */
  stoppable: boolean;
  /** 只读态下仅因 ops 放行停止（如外部直答话题）而允许在底部只读条触发停止 */
  readonlyStoppable: boolean;
  /** 本会话主角当前运行中的任务号；未运行或已确认结束时恒为空串 */
  liveJobId: string;
  /** 停止按钮非“正在停”状态下的明确悬停说明 */
  stopIdleTitle: string;
}

const STOP_IDLE_TITLE: Record<ConversationRoomKind, string> = {
  butler: '停止管家当前任务',
  lead: '停止负责人当前任务',
  topic: '停止当前任务',
};

/** 统一解析三类房间的运行态、排队态、可停止态与精准停止目标任务号 */
export function resolveRoomRuntimeState(input: RoomRuntimeInput): RoomRuntimeState {
  const { kind, topicKey, ownTurnsReady, ownTurns, roomTurns, topic, qKeys, snapLive, readonly = false, allowReadonlyStop = false, canStop = true } = input;
  const scopedOwn: readonly RoomTurnLike[] = kind === 'topic'
    ? ownTurns
    : filterOwnTurns(ownTurns, topicKey, true);
  const fallbackScoped: readonly RoomTurnLike[] = ownTurnsReady
    ? scopedOwn
    : roomTurns
      ? filterOwnTurns(roomTurns, topicKey, true)
      : scopedOwn;

  const topicView: SelectedTopicView | null = topic
    ? selectTopicView(topic, { qKeys, live: snapLive })
    : null;
  const queuedNow: boolean = Boolean(topicView?.queued);
  const rawRunning: boolean = resolveTopicRunning({
    turnsReady: ownTurnsReady,
    turns: scopedOwn,
    topicKey: kind === 'topic' ? undefined : topicKey,
    snapTopic: topic,
    qKeys,
  });
  // 首帧轮次尚未就绪且快照明确处于“排队”时，归入 queuedNow 而非 running，避免误触发插话目标号或运行胶囊
  const running: boolean = !ownTurnsReady && queuedNow ? false : rawRunning;
  const ownHasRunningTurn: boolean = fallbackScoped.some(
    (t: RoomTurnLike) => isRunningTurn(t) && (!t.topic_key || t.topic_key === topicKey),
  );
  const stoppable: boolean = (running || queuedNow) && !readonly && canStop;
  const readonlyStoppable: boolean = (running || queuedNow) && readonly && allowReadonlyStop && canStop;
  const liveJobId: string = running
    ? runningTargetJobId(ownTurnsReady ? scopedOwn : fallbackScoped, topicKey)
    : '';

  return {
    running,
    ownHasRunningTurn,
    queuedNow,
    stoppable,
    readonlyStoppable,
    liveJobId,
    stopIdleTitle: STOP_IDLE_TITLE[kind],
  };
}

export interface ComposerSendModeInput {
  hasStop: boolean;
  stopping: boolean;
  hasDraft: boolean;
  hasCustomSubmit: boolean;
  canSubmit: boolean;
  fresh: boolean;
  queueSend: boolean;
  queueAction: boolean;
  autoQueue: boolean;
  /** 本次直接回车/点击发送是否真的作为“补充到当前轮”送往当前会话（大厅与协作路由恒为 false） */
  steerOnSend: boolean;
  canStopAndRecall: boolean;
  hasStopAndRecall: boolean;
}

export interface ComposerSendMode {
  showSend: boolean;
  showQueueBtn: boolean;
  showStopRecall: boolean;
  /** 桌面与手机统一口径：是否以排队样式/投递发出（仅当允许 queueSend 时 stopping 才转排队） */
  sendAsQueue: boolean;
  /** 主发送按钮的语义分类：排到下一轮 / 补充到当前轮 / 常规发送 */
  sendActionKind: 'queue' | 'steer' | 'normal';
}

/** 统一桌面端与手机端 Composer 右侧按钮组的可见性、排队切换与语义分类 */
export function resolveComposerSendMode(input: ComposerSendModeInput): ComposerSendMode {
  const showSend: boolean = !input.hasStop || input.hasDraft || Boolean(input.hasCustomSubmit && input.canSubmit);
  const showQueueBtn: boolean = input.queueAction && !input.fresh && !input.hasCustomSubmit && input.hasDraft;
  const showStopRecall: boolean = Boolean(
    input.hasStop
    && !input.stopping
    && !input.hasDraft
    && input.canStopAndRecall
    && input.hasStopAndRecall
    && !input.fresh
    && !input.hasCustomSubmit,
  );
  const sendAsQueue: boolean = !input.fresh && !input.hasCustomSubmit && (input.autoQueue || (input.stopping && input.queueSend));
  const sendActionKind: ComposerSendMode['sendActionKind'] = sendAsQueue
    ? 'queue'
    : !input.fresh && !input.hasCustomSubmit && input.steerOnSend
      ? 'steer'
      : 'normal';

  return {
    showSend,
    showQueueBtn,
    showStopRecall,
    sendAsQueue,
    sendActionKind,
  };
}
