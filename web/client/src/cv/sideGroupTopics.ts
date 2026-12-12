/** 侧栏与移动端专项卡统一的分组话题折叠纯函数（管家、全部专项与群聊共用同一套规则）：
 *  - 活的话题（等你、未看失败停住了、可能卡住、在做、有结果未读）始终全露、绝不截断；
 *  - 已打开看过的失败话题，或同专项下已有更新活跃/完结话题接管时，自动静默退入普通区并保留原状态标与快捷重跑入口；
 *  - 当前打开的话题保底外露，不占默认名额；
 *  - 已读完结的话题默认留最近 GROUP_CALM_DEFAULT 条并视觉微弱退让，余量收进「更早的 N 个」原地按 GROUP_EXPAND_STEP 步进展开（无硬上限）；
 *  - 绝不折 1 条：折起前若只多出 1 条直接全露，不出现「更早的 1 个」。 */
import { useSyncExternalStore } from 'react';
import type { RecoverPayload, SnapshotTopic } from '@shared/api.interface';
import { seenToken } from '@client/src/data/topicSeen';
import { isLeftGroup, topicAllows } from './groups';
import { byNumberDesc } from './lib';
import { recoverPayload, recoverPlan } from './recover';
import { isOrdinaryTopic, selectIsLiveTopic, selectRoleActivity, selectTopicView } from './topicSelectors';

/** 每个分组默认外露的近期已读完结话题条数 */
export const GROUP_CALM_DEFAULT = 3;
/** 原地渐进展开步长（无硬上限） */
export const GROUP_EXPAND_STEP = 25;
/** 侧栏已看失败话题签名的本机持久化键（最多留最近 200 条，防止无界增长） */
export const SIDE_STOPPED_SEEN_KEY = 'covey.sideStoppedSeen.v1';
const MAX_STOPPED_SEEN_ENTRIES = 200;

export interface GroupTopicsSelection {
  shown: SnapshotTopic[];
  /** 原地展开多出来的更早片段第一条的 key（未展开时为 null） */
  expandedDividerKey: string | null;
  /** 原地展开多露出的更早条数 */
  expandedCount: number;
  /** 仍折在「更早」里的条数（非 0 时一定 >= 2） */
  hiddenCount: number;
  /** 仅活跃模式下被隐藏的已读完结条数 */
  hiddenCalmCount: number;
  /** 是否处于原地展开状态 */
  isExpanded: boolean;
  /** 下一次点击展开应传入的 extraShown 值 */
  nextExtra: number;
  /** 下一次点击实际会新露出的条数 */
  nextStepCount: number;
}

export interface SelectGroupTopicsInput {
  ordered: readonly SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  activeKey?: string;
  extraShown?: number;
  activeOnly?: boolean;
  calmDefault?: number;
  expandStep?: number;
}

export interface ProjectGroupCounts {
  waiting: number;
  stopped: number;
  stuck: number;
  running: number;
  leadWaiting: boolean;
  leadRunning: boolean;
  leadLive: boolean;
}

export interface QuickRerunAction {
  payload: RecoverPayload;
  label: string;
}

/** 标识一条失败话题当前这一轮失败的版本签名：重跑并再次失败后签名变化，立刻重新回到高优提醒 */
export function stoppedFailureSig(
  t: Pick<SnapshotTopic, 'round' | 'updated_at' | 'latest_job_id' | 'latest_key'>,
): string {
  return seenToken(t);
}

/** 解析本机持久化保存的已看失败签名映射 */
export function parseStoppedSeenMap(raw: string | null): Record<string, string> {
  if (!raw) return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (k && typeof v === 'string' && v) out[k] = v;
    }
    return out;
  } catch {
    return {};
  }
}

/** 比较两条话题的新旧（优先采用不随心跳变化的单调 T 号与开工时间 started_at，确保排序与退场判定稳定） */
function isStrictlyNewerTopic(
  cand: Pick<SnapshotTopic, 'number' | 'started_at' | 'updated_at'>,
  base: Pick<SnapshotTopic, 'number' | 'started_at' | 'updated_at'>,
): boolean {
  const cn: number | null = typeof cand.number === 'number' && Number.isFinite(cand.number) && cand.number > 0 ? cand.number : null;
  const bn: number | null = typeof base.number === 'number' && Number.isFinite(base.number) && base.number > 0 ? base.number : null;
  if (cn !== null && bn !== null && cn !== bn) return cn > bn;
  const cs: number | null = typeof cand.started_at === 'number' && Number.isFinite(cand.started_at) && cand.started_at > 0 ? cand.started_at : null;
  const bs: number | null = typeof base.started_at === 'number' && Number.isFinite(base.started_at) && base.started_at > 0 ? base.started_at : null;
  if (cs !== null && bs !== null && cs !== bs) return cs > bs;
  return (cand.updated_at || 0) > (base.updated_at || 0);
}

/** 判断同专项下是否已有更新且处于活跃/完结（非失败、非手动停止、非空闲）的话题接管；
 *  须同时满足“失败发生时刻早于接管话题开工时刻”，避免把并行老话题刚发生且用户未看的新失败静默退场。 */
export function hasNewerProjectTakeover(
  topic: SnapshotTopic,
  allTopics: readonly SnapshotTopic[],
  opts: { qKeys?: ReadonlySet<string>; live?: boolean } = {},
): boolean {
  if (!topic.project_key || !isOrdinaryTopic(topic)) return false;
  const failAt: number = typeof topic.updated_at === 'number' && Number.isFinite(topic.updated_at) ? topic.updated_at : 0;
  if (failAt <= 0) return false;
  for (const other of allTopics) {
    if (other.key === topic.key || other.project_key !== topic.project_key || !isOrdinaryTopic(other)) continue;
    if (!isStrictlyNewerTopic(other, topic)) continue;
    const takeoverStartAt: number = typeof other.started_at === 'number' && Number.isFinite(other.started_at) ? other.started_at : 0;
    if (takeoverStartAt <= 0 || failAt >= takeoverStartAt) continue;
    const v = selectTopicView(other, { qKeys: opts.qKeys, live: opts.live });
    if (v.doing || v.waiting || v.stuck || v.finished || v.unreadResult) return true;
  }
  return false;
}

/** 计算侧栏可自动静默退场到普通区的失败话题集合（已看过同轮失败，或同专项已有更新话题接管） */
export function resolveRetiredStoppedKeys(
  topics: readonly SnapshotTopic[],
  stoppedKeys: ReadonlySet<string>,
  seenMap: Readonly<Record<string, string>>,
  opts: { qKeys?: ReadonlySet<string>; live?: boolean } = {},
): Set<string> {
  const retired = new Set<string>();
  if (!stoppedKeys.size) return retired;
  for (const t of topics) {
    if (!isOrdinaryTopic(t) || !stoppedKeys.has(t.key)) continue;
    if (opts.qKeys?.has(t.key)) continue;
    const seenSig: string | undefined = seenMap[t.key];
    if (seenSig && seenSig === stoppedFailureSig(t)) {
      retired.add(t.key);
      continue;
    }
    if (hasNewerProjectTakeover(t, topics, opts)) {
      retired.add(t.key);
    }
  }
  return retired;
}

/** 从原始失败集合中剔除已静默退场的话题，得到仍需高优红点提醒的失败集合 */
export function activeStoppedKeys(
  stoppedKeys: ReadonlySet<string>,
  retiredStoppedKeys?: ReadonlySet<string>,
): Set<string> {
  if (!retiredStoppedKeys?.size) return new Set<string>(stoppedKeys);
  const out = new Set<string>();
  for (const k of stoppedKeys) {
    if (!retiredStoppedKeys.has(k)) out.add(k);
  }
  return out;
}

/** 判定话题是否属于「活的」：等你、未退场的停住了、可能卡住、在做（含排队），或有结果未读 */
export function isLiveTopic(
  t: SnapshotTopic,
  stoppedKeys: ReadonlySet<string>,
  qKeys: ReadonlySet<string>,
  live = true,
  retiredStoppedKeys?: ReadonlySet<string>,
): boolean {
  if (retiredStoppedKeys?.has(t.key) && !qKeys.has(t.key)) {
    const v = selectTopicView(t, { stoppedKeys, qKeys, live });
    if (v.stopped && !v.waiting && !v.doing && !v.stuck && !v.unreadResult) return false;
  }
  return selectIsLiveTopic(t, { stoppedKeys, qKeys, live });
}

/** 判定专项负责人（kind === 'lead'）是否处于待答或运行中（含排队），口径与看板和手机端一致 */
export function leadActivity(
  lead: SnapshotTopic | undefined,
  qKeys: ReadonlySet<string>,
  live = true,
): { waiting: boolean; running: boolean; live: boolean } {
  const role = selectRoleActivity(lead, { qKeys, live });
  return { waiting: role.waiting, running: role.running, live: role.live };
}

/** 专项分组活跃计数：合并子话题与有待答/运行中/排队的专项负责人，统一走 topicSelectors；
 *  普通话题的「可能卡住（stuck）」独立计入 stuck（属要你处理，不混入 running），与服务端 countProjectTopics 及 asks.stuck 口径一致。 */
export function projectGroupCounts(
  own: readonly SnapshotTopic[],
  lead: SnapshotTopic | undefined,
  stoppedKeys: ReadonlySet<string>,
  qKeys: ReadonlySet<string>,
  live = true,
): ProjectGroupCounts {
  const la = leadActivity(lead, qKeys, live);
  let topicWaiting = 0;
  let topicStopped = 0;
  let topicStuck = 0;
  let topicRunning = 0;
  for (const t of own) {
    const v = selectTopicView(t, { stoppedKeys, qKeys, live });
    if (v.waiting) topicWaiting += 1;
    else if (v.stopped) topicStopped += 1;
    else if (v.stuck) topicStuck += 1;
    else if (v.doing) topicRunning += 1;
  }
  return {
    waiting: topicWaiting + (la.waiting ? 1 : 0),
    stopped: topicStopped,
    stuck: topicStuck,
    running: topicRunning + (la.running ? 1 : 0),
    leadWaiting: la.waiting,
    leadRunning: la.running,
    leadLive: la.live,
  };
}

/** 对齐侧栏专项分组与看板/手机角标的「停住」计数口径：退场仅让列表项下沉普通区，不再扣除分组停住数 */
export function retireProjectGroupCounts(
  counts: ProjectGroupCounts,
  _own: readonly SnapshotTopic[],
  _retiredStoppedKeys: ReadonlySet<string>,
  _qKeys: ReadonlySet<string>,
  _live = true,
): ProjectGroupCounts {
  return counts;
}

/** 解析侧栏失败话题的一键快捷重跑参数与按钮文案（严格校验群权限、topicAllows 与 job_id） */
export function quickRerunAction(t: SnapshotTopic): QuickRerunAction | null {
  if (!isOrdinaryTopic(t) || isLeftGroup(t) || !topicAllows(t, 'recover')) return null;
  const jobId: string = String(t.latest_job_id ?? '').trim();
  if (!jobId) return null;
  if (t.latest_failure && Array.isArray(t.latest_failure.actions)) {
    const plan = recoverPlan(t.latest_failure, { canSwitch: false });
    const pick = plan.buttons.find((b) => b.primary && b.how === 'recover' && b.key !== 'stop_auto_retry')
      ?? plan.buttons.find((b) => b.how === 'recover' && b.key !== 'stop_auto_retry');
    if (pick) {
      const payload = recoverPayload(jobId, pick.key);
      if (payload) return { payload, label: pick.label };
    }
  }
  const fallback = recoverPayload(jobId, 'continue');
  return fallback ? { payload: fallback, label: '检查并继续' } : null;
}

/** 桌面侧栏当前作用域下「只看活跃 N」计数：纳入有待答或运行中的专项负责人（kind === 'lead'） */
export function countScopeLive(input: {
  scope: string;
  looseLive: number;
  allTopicLive: number;
  projects: readonly { key: string; topicLive: number; leadLive: boolean }[];
}): number {
  if (input.scope === 'butler') return input.looseLive;
  if (input.scope !== 'all') {
    const found = input.projects.find((p) => p.key === input.scope);
    return found ? found.topicLive + (found.leadLive ? 1 : 0) : 0;
  }
  const leadLiveCount: number = input.projects.reduce((sum: number, p) => sum + (p.leadLive ? 1 : 0), 0);
  return input.allTopicLive + leadLiveCount;
}

/** 活的话题按紧急度排序：等你 > 停住了 > 在做（含排队）> 有结果未读，同档按 T 号倒序 */
export function sortHotTopics(
  topics: readonly SnapshotTopic[],
  waitingKeys: ReadonlySet<string>,
  stoppedKeys: ReadonlySet<string>,
): SnapshotTopic[] {
  const rank = (t: SnapshotTopic): number => {
    if (waitingKeys.has(t.key)) return 0;
    if (stoppedKeys.has(t.key)) return 1;
    const v = selectTopicView(t, { qKeys: waitingKeys, stoppedKeys });
    if (v.doing || v.stuck) return 2;
    return 3;
  };
  return [...topics].sort((a: SnapshotTopic, b: SnapshotTopic) => rank(a) - rank(b) || byNumberDesc(a, b));
}

/** 从已排好序的分组话题里选出应画条目与原地展开状态（管家、全部专项、群聊共用） */
export function selectGroupTopics(input: SelectGroupTopicsInput): GroupTopicsSelection {
  const { ordered, hotKeys } = input;
  const activeKey: string = input.activeKey ?? '';
  const activeOnly: boolean = Boolean(input.activeOnly);
  const calmDefault: number = Math.max(0, input.calmDefault ?? GROUP_CALM_DEFAULT);
  const expandStep: number = Math.max(1, input.expandStep ?? GROUP_EXPAND_STEP);
  const extra: number = Math.max(0, input.extraShown ?? 0);

  if (activeOnly) {
    const shown: SnapshotTopic[] = ordered.filter(
      (t: SnapshotTopic) => hotKeys.has(t.key) || (activeKey !== '' && t.key === activeKey),
    );
    return {
      shown,
      expandedDividerKey: null,
      expandedCount: 0,
      hiddenCount: 0,
      hiddenCalmCount: Math.max(0, ordered.length - shown.length),
      isExpanded: false,
      nextExtra: 0,
      nextStepCount: 0,
    };
  }

  const calmList: SnapshotTopic[] = ordered.filter((t: SnapshotTopic) => !hotKeys.has(t.key));
  const activeCalmIdx: number = activeKey ? calmList.findIndex((t: SnapshotTopic) => t.key === activeKey) : -1;

  // 先算默认折叠态下实际会露出多少条已完结话题（含「绝不折 1 条」吸收）
  let baseSeq: number = Math.min(calmList.length, calmDefault);
  const baseActiveTail: boolean = activeCalmIdx >= baseSeq;
  if (calmList.length - baseSeq - (baseActiveTail ? 1 : 0) === 1) {
    baseSeq = calmList.length;
  }

  // 再算叠加上 extra 后的目标已完结条数（同样遵守「绝不折 1 条」）
  let seqQuota: number = Math.min(calmList.length, Math.max(baseSeq, calmDefault + extra));
  const activeTail: boolean = activeCalmIdx >= seqQuota;
  if (calmList.length - seqQuota - (activeTail ? 1 : 0) === 1) {
    seqQuota = calmList.length;
  }

  const basePicked = new Set<string>();
  for (const t of ordered) {
    if (hotKeys.has(t.key)) basePicked.add(t.key);
  }
  for (let i = 0; i < baseSeq; i += 1) {
    basePicked.add(calmList[i].key);
  }
  if (activeKey && ordered.some((t: SnapshotTopic) => t.key === activeKey)) {
    basePicked.add(activeKey);
  }

  const picked = new Set<string>(basePicked);
  for (let i = baseSeq; i < seqQuota; i += 1) {
    picked.add(calmList[i].key);
  }

  const shown: SnapshotTopic[] = ordered.filter((t: SnapshotTopic) => picked.has(t.key));
  const hiddenCount: number = Math.max(0, ordered.length - shown.length);
  const firstNew: SnapshotTopic | undefined = extra > 0
    ? shown.find((t: SnapshotTopic) => !basePicked.has(t.key))
    : undefined;
  const expandedCount: number = extra > 0 ? Math.max(0, shown.length - basePicked.size) : 0;
  const isExpanded: boolean = expandedCount > 0;
  const expandedDividerKey: string | null = isExpanded ? (firstNew?.key ?? null) : null;

  let nextExtra: number = extra;
  let nextStepCount = 0;
  if (hiddenCount > 0) {
    if (hiddenCount <= expandStep + 1) {
      nextStepCount = hiddenCount;
      nextExtra = extra + hiddenCount;
    } else {
      nextStepCount = expandStep;
      nextExtra = extra + expandStep;
    }
  }

  return {
    shown,
    expandedDividerKey,
    expandedCount,
    hiddenCount,
    hiddenCalmCount: 0,
    isExpanded,
    nextExtra,
    nextStepCount,
  };
}

/* ---------- 本机已看失败话题签名 store（桌面侧栏与手机 SwitcherSheet 共享） ---------- */

let stoppedSeenState: Readonly<Record<string, string>> = (() => {
  try {
    if (typeof window === 'undefined') return {};
    return parseStoppedSeenMap(window.localStorage.getItem(SIDE_STOPPED_SEEN_KEY));
  } catch {
    return {};
  }
})();

const stoppedSeenListeners = new Set<() => void>();

export const getStoppedSeenMap = (): Readonly<Record<string, string>> => stoppedSeenState;

export const useStoppedSeenMap = (): Readonly<Record<string, string>> =>
  useSyncExternalStore(
    (cb: () => void) => {
      stoppedSeenListeners.add(cb);
      return () => stoppedSeenListeners.delete(cb);
    },
    getStoppedSeenMap,
    () => stoppedSeenState,
  );

/** 记录用户已点开看过某条失败话题的当前失败轮次签名 */
export function markStoppedTopicSeen(key: string, sig: string): void {
  if (!key || !sig || stoppedSeenState[key] === sig) return;
  const next: Record<string, string> = { ...stoppedSeenState, [key]: sig };
  const keys = Object.keys(next);
  if (keys.length > MAX_STOPPED_SEEN_ENTRIES) {
    for (const dropKey of keys.slice(0, keys.length - MAX_STOPPED_SEEN_ENTRIES)) {
      delete next[dropKey];
    }
  }
  stoppedSeenState = next;
  try {
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(SIDE_STOPPED_SEEN_KEY, JSON.stringify(next));
    }
  } catch {
    /* 静默降级 */
  }
  stoppedSeenListeners.forEach((fn: () => void) => fn());
}
