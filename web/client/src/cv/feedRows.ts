/**
 * 对话流三层分层与并组（docs/ui.md 5.5 节）：纯函数，把分组后的轮次（Group[]）收束为三种行：
 *   1. dialog（对话块）：用户本人说的话、回你的话、本房间主角自己醒来的汇报；
 *   2. act（动作行）：单条二级/三级动态，或不可并组的“等你 / 出错 / 卡住 / 在做协作”；
 *   3. cluster（动态组）：相邻两条及以上可并组的非对话条目自动合并成一行，点开原地展开。
 *
 * 判断“回你的”还是“自己醒来”优先读结构化字段（source、auto、event），老数据保留前缀兜底。
 */
import type { CollabView, QuestionView, RoomScopeKind, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnSource, TurnView } from '@shared/api.interface';
import { ASK_LIVE } from '@shared/collab';
import type { Group } from './collab';
import { dayKey, shortWhen } from './format';
import type { ReplyRef } from './replyRef';
import { handoverGoes, isHandoverReceipt, parseHandoverLine, type RoomTurn } from './room';
import { asSystemEvent, isSystemOwner } from './systemTurn';
import { isFailedTurn, isRunningTurn, isStuckTurn } from './topicSelectors';

/** 动作行的细分种类，决定图标、文案与展开后的呈现 */
export type ActKind =
  | 'relay'
  | 'lead_auto'
  | 'wake'
  | 'handover'
  | 'question'
  | 'collab'
  | 'collab_receipt'
  | 'system'
  | 'project'
  | 'event';

/** 动态组计数归类 */
export type ActBucket =
  | 'relay'
  | 'lead_auto'
  | 'wake'
  | 'handover'
  | 'collab'
  | 'system'
  | 'project'
  | 'other';

export interface DialogRow {
  kind: 'dialog';
  key: string;
  group: Group;
  /** 本房间主角自己醒来的汇报：头行标明自醒来源，正文默认收起至结论段 */
  autoReport: boolean;
  /** 正在等用户拍板的问题所对应的来源/前文详细说明卡（对应 open question 的 token 列表） */
  questionContextFor?: string[];
  at: number | null;
}

export interface ActRowItem {
  kind: 'act';
  key: string;
  actKind: ActKind;
  tier: 2 | 3;
  /** 等你、出错/卡住、在做协作绝不并组 */
  pinned: boolean;
  bucket: ActBucket;
  turn: RoomTurn;
  group: Group;
  /** 涉及的话题短标（如 T12），用于动态组摘要 */
  topicTag?: string;
  at: number | null;
}

export interface ClusterRow {
  kind: 'cluster';
  key: string;
  items: ActRowItem[];
  summary: string;
  fromAt: number | null;
  toAt: number | null;
  at: number | null;
}

export type FeedRow = DialogRow | ActRowItem | ClusterRow;

export interface FeedRowContext {
  mode: 'topic' | 'chat';
  room?: { scope?: RoomScopeKind; lead?: { key: string; project: string } } | null;
  topicKey: string;
  butlerKey?: string | null;
  snap?: (Pick<SnapshotResponse, 'projects' | 'topics'> & { questions?: readonly QuestionView[] }) | undefined;
  collabs?: ReadonlyMap<string, CollabView>;
  replyMap?: ReadonlyMap<string, ReplyRef>;
}

interface PromotedSubtopicTurns {
  /** 用户在房间里直接 @ 单个子话题追问后，该子话题在有效时间窗内的首条直接回复 */
  directKeys: Set<string>;
  /** 本页待答问题在发问前时间贴近的来源/前文详细说明轮次（turn.key -> question tokens） */
  questionContext: Map<string, string[]>;
}

/** 直接 @ 追问后认领直接回复的最大时间窗（2 小时），避免过期标记误提后续常规交回 */
const DIRECT_REPLY_WINDOW_SEC = 2 * 3600;
/** 待答问题前文说明卡的回溯下限（发问前 2 小时）与时钟宽限上限（发问后 30 秒） */
const QUESTION_CONTEXT_LOOKBACK_SEC = 2 * 3600;
const QUESTION_CONTEXT_GRACE_SEC = 30;

function isSubtopicKey(key: string, ctx: FeedRowContext, leads: ReadonlySet<string>): boolean {
  if (!key) return false;
  if (ctx.butlerKey && key === ctx.butlerKey) return false;
  if (ctx.room?.lead && key === ctx.room.lead.key) return false;
  return !leads.has(key);
}

/** 仅识别用户直接点名单个子话题的发件行（synth === 'sent' 且非多人协作），绝不把管家转派或协作协助方的 targets 混算进来 */
function directSubtopicTargetOf(o: TurnView, ctx: FeedRowContext, leads: ReadonlySet<string>): string {
  const rtO = o as RoomTurn;
  if (rtO.synth !== 'sent') return '';
  if (rtO.routeView?.helpers?.length) return '';
  if (rtO.targets && rtO.targets.length > 1) return '';
  const target: string = rtO.ref || rtO.topic_key || '';
  return isSubtopicKey(target, ctx, leads) ? target : '';
}

function collectPromotedSubtopicTurns(
  groups: readonly Group[],
  ctx: FeedRowContext,
  leads: ReadonlySet<string>,
  topics: ReadonlyMap<string, SnapshotTopic>,
): PromotedSubtopicTurns {
  const directKeys = new Set<string>();
  const questionContext = new Map<string, string[]>();
  if (!ctx.room) return { directKeys, questionContext };

  const pendingDirect = new Map<string, number>();
  const agentTurnsByTopic = new Map<string, { key: string; at: number; hasBody: boolean }[]>();
  const synthQuestions: { token: string; topicKey: string; at: number | null }[] = [];

  for (const g of groups) {
    for (const o of g.owner) {
      if (o.merged || (o.by && o.by !== 'owner') || isSystemOwner(o)) continue;
      const target: string = directSubtopicTargetOf(o, ctx, leads);
      if (target) {
        const ownerAt: number = o.started_at ?? (o as RoomTurn).room_at ?? 0;
        pendingDirect.set(target, ownerAt);
      }
    }
    const ag: TurnView | null = g.agent;
    if (!ag) continue;
    const rt: RoomTurn = toRoomTurn(ag, ctx.topicKey);
    if (rt.role === 'event') {
      if (rt.synth === 'question' && rt.topic_key) {
        synthQuestions.push({
          token: rt.key.replace(/^q-/u, ''),
          topicKey: rt.topic_key,
          at: rt.room_at || rt.started_at || null,
        });
      }
      continue;
    }
    if (rt.role === 'owner' || !isSubtopicKey(rt.topic_key, ctx, leads)) continue;
    const turnAt: number = rt.ended_at ?? rt.started_at ?? rt.room_at ?? 0;
    const list = agentTurnsByTopic.get(rt.topic_key) ?? [];
    list.push({ key: rt.key, at: turnAt, hasBody: Boolean((rt.body ?? '').trim()) });
    agentTurnsByTopic.set(rt.topic_key, list);
    const askedAt: number | undefined = pendingDirect.get(rt.topic_key);
    if (askedAt !== undefined) {
      pendingDirect.delete(rt.topic_key);
      const inWindow: boolean = askedAt <= 0 || turnAt <= 0
        || (turnAt >= askedAt - QUESTION_CONTEXT_GRACE_SEC && turnAt - askedAt <= DIRECT_REPLY_WINDOW_SEC);
      if (inWindow) directKeys.add(rt.key);
    }
  }

  // 待答问题前文说明卡只限定在专项负责人页内为本专项自己的待答题匹配，不在全部动态或管家大厅拆碎期间动态
  const leadRoom = ctx.room.lead;
  if (!leadRoom || ctx.room.scope === 'activity') {
    return { directKeys, questionContext };
  }

  const seenQuestionTokens = new Set<string>();
  const linkContext = (token: string, targetTopic: string, askedAt: number | null): void => {
    if (!isSubtopicKey(targetTopic, ctx, leads) || askedAt === null || askedAt <= 0) return;
    const turns = agentTurnsByTopic.get(targetTopic);
    if (!turns?.length) return;
    const lower: number = askedAt - QUESTION_CONTEXT_LOOKBACK_SEC;
    const upper: number = askedAt + QUESTION_CONTEXT_GRACE_SEC;
    let picked: { key: string; at: number; hasBody: boolean } | undefined;
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const cand = turns[i];
      if (cand.at >= lower && cand.at <= upper && cand.hasBody) {
        picked = cand;
        break;
      }
    }
    if (!picked) {
      for (let i = turns.length - 1; i >= 0; i -= 1) {
        const cand = turns[i];
        if (cand.at >= lower && cand.at <= upper) {
          picked = cand;
          break;
        }
      }
    }
    if (!picked) return;
    const tokens: string[] = questionContext.get(picked.key) ?? [];
    if (!tokens.includes(token)) tokens.push(token);
    questionContext.set(picked.key, tokens);
  };

  for (const q of ctx.snap?.questions ?? []) {
    if (q.state !== 'open') continue;
    const inLeadProject: boolean = q.topic_key === leadRoom.key
      || q.project_key === leadRoom.project
      || topics.get(q.topic_key)?.project_key === leadRoom.project;
    if (!inLeadProject) continue;
    seenQuestionTokens.add(q.token);
    const askedAt: number | null = typeof q.asked_at === 'number' && q.asked_at > 0 ? q.asked_at : null;
    if (q.source_topic_key) linkContext(q.token, q.source_topic_key, askedAt);
    if (isSubtopicKey(q.topic_key, ctx, leads)) linkContext(q.token, q.topic_key, askedAt);
  }
  for (const sq of synthQuestions) {
    if (seenQuestionTokens.has(sq.token)) continue;
    if (topics.get(sq.topicKey)?.project_key !== leadRoom.project) continue;
    if (isSubtopicKey(sq.topicKey, ctx, leads)) linkContext(sq.token, sq.topicKey, sq.at);
  }

  return { directKeys, questionContext };
}

const AUTO_SOURCES: ReadonlySet<TurnSource> = new Set<TurnSource>(['wake', 'schedule', 'bridge_wake']);
const SYSTEM_SOURCES: ReadonlySet<TurnSource> = new Set<TurnSource>(['schedule', 'bridge_wake', 'wake', 'handover']);
const LEGACY_AUTO_BODY = /^(?:同步进展|自动唤醒|负责人调度)[：:·\s]/u;
const LEGACY_SYSTEM_HEAD = /^(?:到点回来看|周期任务|转给管家|叫醒负责人|后台命令|定时回看)/u;

/** 取一组的代表时刻（秒）：优先第一句原话，其次回答的开始/结束或房间时刻 */
export function groupTime(g: Group): number | null {
  const rt = g.agent as RoomTurn | null;
  return g.owner[0]?.started_at ?? g.agent?.started_at ?? g.agent?.ended_at ?? (rt?.room_at || null);
}

/** 这一条回答是否由系统自动唤醒/定时触发（优先认结构化 auto/source，老数据退回承接锚点与前缀） */
export function isAutoAgentTurn(t: Pick<TurnView, 'auto' | 'source' | 'body'>, replyRef?: ReplyRef): boolean {
  if (t.auto === true) return true;
  if (t.source) return AUTO_SOURCES.has(t.source);
  if (replyRef?.kind === 'sync') return true;
  if (replyRef?.kind === 'reply') return false;
  return LEGACY_AUTO_BODY.test((t.body ?? '').trim());
}

function isSystemEvent(t: Pick<TurnView, 'source' | 'body'>): boolean {
  if (t.source && SYSTEM_SOURCES.has(t.source)) return true;
  const head: string = (t.body ?? '').trimStart().split('\n', 1)[0] ?? '';
  return LEGACY_SYSTEM_HEAD.test(head);
}

function isLiveReceipt(rt: RoomTurn, c: CollabView | undefined, here: string): boolean {
  const rows: TurnView[] = rt.rows ?? [];
  const lastAgent: TurnView | undefined = [...rows].reverse().find((x: TurnView) => x.role !== 'owner' && x.role !== 'event');
  if (lastAgent && (isRunningTurn(lastAgent) || isFailedTurn(lastAgent.status) || isStuckTurn(lastAgent.status))) return true;
  const mine = (c?.asks ?? []).filter((a) => a.to === here);
  const lastAsk = mine[mine.length - 1];
  return Boolean(lastAsk && (ASK_LIVE.has(lastAsk.state) || lastAsk.state === 'failed' || lastAsk.state === 'not_taken'));
}

function toRoomTurn(t: TurnView, fallbackTopicKey: string): RoomTurn {
  const rt = t as RoomTurn;
  return rt.topic_key !== undefined && rt.room_at !== undefined
    ? rt
    : { ...t, topic_key: t.topic_key ?? fallbackTopicKey, room_at: t.started_at ?? t.ended_at ?? 0 };
}

function topicTagOf(topicKey: string, topics: ReadonlyMap<string, SnapshotTopic>): string | undefined {
  const t: SnapshotTopic | undefined = topics.get(topicKey);
  if (!t) return undefined;
  return t.number ? `T${t.number}` : (t.title ? t.title.slice(0, 12) : undefined);
}

function systemOwnerRow(o: TurnView, fallbackTopicKey: string): ActRowItem {
  const ev: RoomTurn = toRoomTurn(asSystemEvent(o), fallbackTopicKey);
  return {
    kind: 'act',
    key: ev.key,
    actKind: 'system',
    tier: 2,
    pinned: isFailedTurn(ev.status) || isStuckTurn(ev.status) || Boolean(ev.failure),
    bucket: 'system',
    turn: ev,
    group: { owner: [], agent: ev, n: 0 },
    at: ev.started_at ?? ev.ended_at ?? (ev.room_at || null),
  };
}

/** 将单个 Group 归类为对话块（dialog）或动作行（act） */
export function classifyGroup(
  g: Group,
  ctx: FeedRowContext,
  leadKeys?: ReadonlySet<string>,
  topicMap?: ReadonlyMap<string, SnapshotTopic>,
  promoted?: PromotedSubtopicTurns,
): DialogRow | ActRowItem {
  const at: number | null = groupTime(g);
  // 用户本人原话永远是一级对话块、绝不并组；若调用方绕过 groupTurns 直接传入纯系统 owner 组，兜底转系统动作行
  if (g.owner.length > 0) {
    if (!g.agent && g.owner.every((o: TurnView) => isSystemOwner(o))) {
      return systemOwnerRow(g.owner[0], ctx.topicKey);
    }
    // 有原话的对话块按第一句原话定 key：回答出来以后不换，不然你刚说的那句整轮重挂（图重取、展开态复位）
    return {
      kind: 'dialog',
      key: `o:${g.owner[0].key}`,
      group: g,
      autoReport: false,
      at,
    };
  }

  const ag: TurnView | null = g.agent;
  if (!ag) {
    return { kind: 'dialog', key: 'empty', group: g, autoReport: false, at };
  }

  const rt: RoomTurn = toRoomTurn(ag, ctx.topicKey);
  const topics: ReadonlyMap<string, SnapshotTopic> = topicMap
    ?? new Map<string, SnapshotTopic>((ctx.snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t]));
  const leads: ReadonlySet<string> = leadKeys
    ?? new Set<string>(
      (ctx.snap?.projects ?? [])
        .map((p: SnapshotProject) => p.lead_topic_key)
        .filter((k): k is string => Boolean(k)),
    );

  // 事件行（role === 'event'）全部归入动作行，其中等你、出错/卡住、在做协作标记 pinned 绝不并组
  if (rt.role === 'event') {
    if (rt.synth === 'question') {
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'question',
        tier: 2,
        pinned: true,
        bucket: 'other',
        turn: rt,
        group: g,
        topicTag: topicTagOf(rt.topic_key, topics),
        at,
      };
    }
    if (rt.synth === 'collab') {
      const c: CollabView | undefined = ctx.collabs?.get(rt.ref ?? '');
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'collab',
        tier: 2,
        pinned: c?.state === 'open',
        bucket: 'collab',
        turn: rt,
        group: g,
        at,
      };
    }
    if (rt.synth === 'receipt') {
      const c: CollabView | undefined = ctx.collabs?.get(rt.ref ?? '');
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'collab_receipt',
        tier: 2,
        pinned: isLiveReceipt(rt, c, ctx.topicKey),
        bucket: 'collab',
        turn: rt,
        group: g,
        at,
      };
    }
    if (rt.synth === 'project') {
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'project',
        tier: 3,
        pinned: false,
        bucket: 'project',
        turn: rt,
        group: g,
        at,
      };
    }
    if (rt.event === 'wake' || Boolean(rt.wake)) {
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'wake',
        tier: 3,
        pinned: isFailedTurn(rt.status) || isStuckTurn(rt.status) || Boolean(rt.failure),
        bucket: 'wake',
        turn: rt,
        group: g,
        at,
      };
    }
    if (rt.event === 'handover' || isHandoverReceipt(rt)) {
      const parsed = parseHandoverLine(rt);
      const hasGoes: boolean = handoverGoes(rt, ctx.snap).length > 0;
      const pinned: boolean = parsed.phase === 'waiting_user'
        || parsed.phase === 'failed'
        || parsed.phase === 'queued'
        || parsed.phase === 'running'
        || hasGoes
        || isFailedTurn(rt.status)
        || isStuckTurn(rt.status)
        || Boolean(rt.failure);
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'handover',
        tier: 2,
        pinned,
        bucket: 'handover',
        turn: rt,
        group: g,
        at,
      };
    }
    if (isSystemEvent(rt)) {
      return {
        kind: 'act',
        key: rt.key,
        actKind: 'system',
        tier: 2,
        pinned: isFailedTurn(rt.status) || isStuckTurn(rt.status) || Boolean(rt.failure),
        bucket: 'system',
        turn: rt,
        group: g,
        at,
      };
    }
    return {
      kind: 'act',
      key: rt.key,
      actKind: 'event',
      tier: 3,
      pinned: isFailedTurn(rt.status) || isStuckTurn(rt.status) || Boolean(rt.failure),
      bucket: 'other',
      turn: rt,
      group: g,
      at,
    };
  }

  // 非事件回答行（role === 'agent' / 'assistant'）按房间归属区分主角对话 vs 二级动态
  const ref: ReplyRef | undefined = ctx.replyMap?.get(rt.key);
  const auto: boolean = isAutoAgentTurn(rt, ref);
  const urgent: boolean = isFailedTurn(rt.status) || isRunningTurn(rt) || isStuckTurn(rt.status) || Boolean(rt.failure);

  // 普通话题页：本话题自己的回答始终是一级对话块
  if (!ctx.room) {
    return { kind: 'dialog', key: rt.key, group: g, autoReport: auto, at };
  }

  // 专项负责人页：负责人的回答与自醒汇报、直接回你 @ 单个子话题追问的回复、以及本专项待答问题时间贴近的来源/前文说明卡是一级对话块；其余子话题交回降为二级动作行
  const qCtxTokens: string[] | undefined = promoted?.questionContext.get(rt.key);
  const directSubtopicReply: boolean = Boolean(promoted?.directKeys.has(rt.key));
  if (ctx.room.lead) {
    if (rt.topic_key === ctx.room.lead.key) {
      return { kind: 'dialog', key: rt.key, group: g, autoReport: auto, at };
    }
    if (directSubtopicReply || qCtxTokens?.length) {
      return {
        kind: 'dialog',
        key: rt.key,
        group: g,
        autoReport: false,
        ...(qCtxTokens?.length ? { questionContextFor: qCtxTokens } : {}),
        at,
      };
    }
    return {
      kind: 'act',
      key: rt.key,
      actKind: 'relay',
      tier: 2,
      pinned: urgent,
      bucket: 'relay',
      turn: rt,
      group: g,
      topicTag: topicTagOf(rt.topic_key, topics),
      at,
    };
  }

  // 管家页：管家本人的对话、回你的负责人回答、负责人自醒失败轮、直接回你的子话题与待答问题前文说明卡是一级对话块；其余负责人自醒汇报与常规话题交回降为二级动作行
  if (ctx.butlerKey && rt.topic_key === ctx.butlerKey) {
    return { kind: 'dialog', key: rt.key, group: g, autoReport: auto, at };
  }
  if (leads.has(rt.topic_key)) {
    if (!auto || isFailedTurn(rt.status)) {
      return { kind: 'dialog', key: rt.key, group: g, autoReport: auto, at };
    }
    return {
      kind: 'act',
      key: rt.key,
      actKind: 'lead_auto',
      tier: 2,
      pinned: urgent,
      bucket: 'lead_auto',
      turn: rt,
      group: g,
      at,
    };
  }
  if (directSubtopicReply || qCtxTokens?.length) {
    return {
      kind: 'dialog',
      key: rt.key,
      group: g,
      autoReport: false,
      ...(qCtxTokens?.length ? { questionContextFor: qCtxTokens } : {}),
      at,
    };
  }

  return {
    kind: 'act',
    key: rt.key,
    actKind: 'relay',
    tier: 2,
    pinned: urgent,
    bucket: 'relay',
    turn: rt,
    group: g,
    topicTag: topicTagOf(rt.topic_key, topics),
    at,
  };
}

/** 动态组一行摘要，如「期间 11 条动态 · T12、T18、T21 等交回 5 次 · 调度 6 次」 */
export function buildClusterSummary(items: readonly ActRowItem[]): string {
  const counts: Record<ActBucket, number> = {
    relay: 0,
    lead_auto: 0,
    wake: 0,
    handover: 0,
    collab: 0,
    system: 0,
    project: 0,
    other: 0,
  };
  const relayTags: string[] = [];
  const seenTags = new Set<string>();
  for (const item of items) {
    counts[item.bucket] += 1;
    if (item.bucket === 'relay' && item.topicTag && !seenTags.has(item.topicTag)) {
      seenTags.add(item.topicTag);
      relayTags.push(item.topicTag);
    }
  }
  const parts: string[] = [`期间 ${items.length} 条动态`];
  if (counts.relay > 0) {
    const shown: string[] = relayTags.slice(0, 3);
    const prefix: string = shown.length
      ? `${shown.join('、')}${relayTags.length > 3 ? ' 等' : ' '}`
      : '话题';
    parts.push(`${prefix}交回 ${counts.relay} 次`);
  }
  if (counts.lead_auto > 0) parts.push(`负责人同步 ${counts.lead_auto} 次`);
  if (counts.wake > 0) parts.push(`调度 ${counts.wake} 次`);
  if (counts.handover > 0) parts.push(`转交 ${counts.handover} 次`);
  if (counts.collab > 0) parts.push(`协作 ${counts.collab} 次`);
  if (counts.system > 0) parts.push(`自动触发 ${counts.system} 次`);
  if (counts.project > 0) parts.push(`专项动态 ${counts.project} 次`);
  if (counts.other > 0) parts.push(`其他 ${counts.other} 条`);
  return parts.join(' · ');
}

/** 格式化动态组起止时间（同一时刻只写一次） */
export function clusterTimeText(fromAt: number | null, toAt: number | null, now?: number): string {
  if (!fromAt && !toAt) return '';
  const a: string = fromAt ? shortWhen(fromAt, now) : '';
  const b: string = toAt ? shortWhen(toAt, now) : '';
  if (a && b && a !== b) return `${a}–${b}`;
  return b || a;
}

/**
 * 将对话分组归整为三种行：相邻 >=2 条可并组动作行（同一天内）自动合并为一个可展开动态组；
 * 对话块与 pinned（等你、出错/卡住、在做协作）自动打断并组，绝不被吞进动态组。
 */
export function buildFeedRows(groups: readonly Group[], ctx: FeedRowContext): FeedRow[] {
  if (!groups.length) return [];
  const topics = new Map<string, SnapshotTopic>((ctx.snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t]));
  const leads = new Set<string>(
    (ctx.snap?.projects ?? [])
      .map((p: SnapshotProject) => p.lead_topic_key)
      .filter((k): k is string => Boolean(k)),
  );
  const promoted: PromotedSubtopicTurns = collectPromotedSubtopicTurns(groups, ctx, leads, topics);

  const out: FeedRow[] = [];
  let buf: ActRowItem[] = [];
  let bufDay = '';

  const flush = (): void => {
    if (!buf.length) return;
    if (buf.length === 1) {
      out.push(buf[0]);
    } else {
      const fromAt: number | null = buf.find((x: ActRowItem) => x.at !== null)?.at ?? null;
      const toAt: number | null = [...buf].reverse().find((x: ActRowItem) => x.at !== null)?.at ?? fromAt;
      out.push({
        kind: 'cluster',
        key: `cl:${buf[0].key}`,
        items: buf,
        summary: buildClusterSummary(buf),
        fromAt,
        toAt,
        at: toAt,
      });
    }
    buf = [];
    bufDay = '';
  };

  for (const g of groups) {
    const batch: (DialogRow | ActRowItem)[] = g.owner.length > 1 && !g.agent && g.owner.every((o: TurnView) => isSystemOwner(o))
      ? g.owner.map((o: TurnView) => systemOwnerRow(o, ctx.topicKey))
      : [classifyGroup(g, ctx, leads, topics, promoted)];
    for (const row of batch) {
      if (row.kind === 'dialog' || row.pinned) {
        flush();
        out.push(row);
        continue;
      }
      const curDay: string = row.at ? dayKey(row.at) : '';
      if (buf.length && bufDay && curDay && curDay !== bufDay) {
        flush();
      }
      buf.push(row);
      if (curDay) bufDay = curDay;
    }
  }
  flush();
  return out;
}

/**
 * 动态组的 key 沿用上一次画的那个组：组的 key 按第一条定（cl:第一条），可第一条会变——贴底跟随时来了新动态，
 * 末屏窗口起点往后挪一组；回底裁剪；并组边界前后挪。第一条一换 key 就变，React 把整组卸掉重挂，展开态跟着丢，
 * 看着是“闪一下自己折起来”。新画的组只要和上一次的某个动态组有同一条，就沿用那个组的 key；一个旧 key 只给一个新组，
 * 认不出来的照旧用自己第一条，和别的组撞了再往后找没人用的。
 */
export function keepClusterKeys(prev: readonly FeedRow[] | null, next: FeedRow[]): FeedRow[] {
  if (!prev?.length) return next;
  const was = new Map<string, string>();
  for (const r of prev) {
    if (r.kind !== 'cluster') continue;
    for (const item of r.items) was.set(item.key, r.key);
  }
  if (!was.size) return next;
  const taken = new Set<string>();
  const kept: (string | null)[] = next.map((r: FeedRow): string | null => {
    if (r.kind !== 'cluster') return null;
    for (const item of r.items) {
      const k: string | undefined = was.get(item.key);
      if (k && !taken.has(k)) {
        taken.add(k);
        return k;
      }
    }
    return null;
  });
  let changed = false;
  const out: FeedRow[] = next.map((r: FeedRow, i: number): FeedRow => {
    if (r.kind !== 'cluster') return r;
    let key: string | null = kept[i];
    if (key === null) {
      const own: string[] = [r.key, ...r.items.map((item: ActRowItem) => `cl:${item.key}`)];
      key = own.find((k: string) => !taken.has(k)) ?? `${r.key}#${i}`;
      taken.add(key);
    }
    if (key === r.key) return r;
    changed = true;
    return { ...r, key };
  });
  return changed ? out : next;
}

/** 判断某行是否包含目标高亮序号或协作 key（用于动态组自动展开） */
export function rowMatchesTarget(
  row: FeedRow,
  hl: { seq: number; topicKey?: string } | null,
  focusCollab: string | null,
): boolean {
  const matchTurn = (t: TurnView): boolean =>
    Boolean(hl && t.seq === hl.seq && (!hl.topicKey || t.topic_key === hl.topicKey));
  if (row.kind === 'dialog') {
    return row.group.owner.some(matchTurn) || Boolean(row.group.agent && matchTurn(row.group.agent));
  }
  if (row.kind === 'act') {
    return matchTurn(row.turn) || Boolean(focusCollab && row.turn.ref === focusCollab);
  }
  return row.items.some((item: ActRowItem) => rowMatchesTarget(item, hl, focusCollab));
}

/** 判断某行是否包含指定轮次 key（用于未读分界线定位） */
export function rowHasTurnKey(row: FeedRow, key: string): boolean {
  if (!key) return false;
  if (row.kind === 'dialog') {
    return row.group.agent?.key === key || row.group.owner.some((o: TurnView) => o.key === key);
  }
  if (row.kind === 'act') return row.turn.key === key;
  return row.items.some((item: ActRowItem) => item.turn.key === key);
}
