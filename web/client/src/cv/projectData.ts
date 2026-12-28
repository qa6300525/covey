import type { ReportResponse, ReportTurn, SettingsAsks, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { cacheShare, closedAt, isLeadBounce, isOwnerClosed, sinceOf } from './reportData';
import { PRESSING, type ToneKey } from './look.gen';
import { byAsked, byNumberDesc, byRecent, isRunning, isWaiting, toneOf } from './lib';
import { isStopped } from './topicText';

/* ---- 专项自己停住的口径（covey core/projects.py pause_tone、halted；docs/ui.md 2.2：护栏停住的专项是“停住了”的红） ----
 * Covey 推的专项 status 是中文：停住、收起、做完、已取消、等你、在做；停住时 status_reason 是护栏的原因
 * （token 用完了、连续唤醒次数到上限、很久没有动静），你自己停的是“主人停止”。 */
const OWNER_STOP = '主人停止';
export const ordinaryProject = (p: SnapshotProject): boolean => !p.is_steward;
/** 护栏停住的专项（停住了，要你处理，能「继续」）：停住、不是你自己停的；认不得的原因也算（和 Covey 一样，不当成你停的） */
export const isHalted = (p: Pick<SnapshotProject, 'status' | 'status_reason'>): boolean => p.status === '停住' && p.status_reason !== OWNER_STOP;
/** 胶囊和卡上的字：护栏停住的“停住了 · token 用完了”，你停的“已停止” */
export function haltWords(p: Pick<SnapshotProject, 'status' | 'status_reason'>): string {
  if (!isHalted(p)) return p.status === '停住' ? '已停止' : p.status;
  return p.status_reason ? `停住了 · ${p.status_reason}` : '停住了';
}

/** 专项是否已置顶（Covey 推来的 pinned_at，正数秒）。 */
export const isPinnedProject = (p: Pick<SnapshotProject, 'pinned_at'>): boolean =>
  typeof p.pinned_at === 'number' && Number.isFinite(p.pinned_at) && p.pinned_at > 0;

/** 刚点过专项置顶/取消置顶的乐观状态（等待快照同步期间生效）。 */
export interface ProjectPinIntent {
  pinned: boolean;
  at: number;
  t: number;
}
export const PROJECT_PIN_INTENT_MS = 15000;

export function withProjectPinIntents<T extends Pick<SnapshotProject, 'key' | 'pinned_at'>>(
  projects: readonly T[],
  intents: ReadonlyMap<string, ProjectPinIntent>,
  nowMs: number,
): T[] {
  if (!intents.size) return projects as T[];
  let changed = false;
  const out = projects.map((p: T): T => {
    const i: ProjectPinIntent | undefined = intents.get(p.key);
    if (!i || nowMs - i.t > PROJECT_PIN_INTENT_MS) return p;
    const cur: boolean = isPinnedProject(p);
    if (i.pinned === cur && (!i.pinned || p.pinned_at === i.at)) return p;
    changed = true;
    if (i.pinned) return { ...p, pinned_at: i.at };
    const rest: T = { ...p };
    delete (rest as { pinned_at?: number }).pinned_at;
    return rest;
  });
  return changed ? out : (projects as T[]);
}

/** 专项是否属于主线（默认副线 side，仅显式 'main' 为主线）。 */
export const isMainLaneProject = (p: Pick<SnapshotProject, 'lane'>): boolean => p.lane === 'main';

/** 刚点过主线/副线切换的乐观状态（等待快照同步期间生效）。 */
export interface ProjectLaneIntent {
  lane: 'main' | 'side';
  t: number;
}
export const PROJECT_LANE_INTENT_MS = 15000;

export function withProjectLaneIntents<T extends Pick<SnapshotProject, 'key' | 'lane'>>(
  projects: readonly T[],
  intents: ReadonlyMap<string, ProjectLaneIntent>,
  nowMs: number,
): T[] {
  if (!intents.size) return projects as T[];
  let changed = false;
  const out = projects.map((p: T): T => {
    const i: ProjectLaneIntent | undefined = intents.get(p.key);
    if (!i || nowMs - i.t > PROJECT_LANE_INTENT_MS) return p;
    const cur: 'main' | 'side' = p.lane === 'main' ? 'main' : 'side';
    if (i.lane === cur) return p;
    changed = true;
    return { ...p, lane: i.lane };
  });
  return changed ? out : (projects as T[]);
}

/** 专项的固定顺序，侧栏、专项页、看板共用：置顶的排在最前（先置顶的在前、新置顶的在后，已有的不挪）；
 * 未置顶的按开的时间固定排、新开的在前（started_at 是 Covey 记的开专项时间），同秒按 key；旧数据没有 started_at 的排最后。
 * 不看话题的动静和专项状态：话题有进展、有题等你时专项不挪位置，那些靠角标和色条看；专项里的话题照旧按动静排 */
type ProjectOrd = Pick<SnapshotProject, 'key' | 'started_at' | 'pinned_at'>;
export const byProjectStart = (a: ProjectOrd, b: ProjectOrd): number => {
  const ap: number = isPinnedProject(a) ? 0 : 1;
  const bp: number = isPinnedProject(b) ? 0 : 1;
  if (ap !== bp) return ap - bp;
  if (ap === 0) return (a.pinned_at as number) - (b.pinned_at as number) || a.key.localeCompare(b.key);
  return (b.started_at ?? 0) - (a.started_at ?? 0) || a.key.localeCompare(b.key);
};

export function projectGroups<T extends { p: SnapshotProject }>(items: T[], earlier: (x: T) => boolean) {
  const groups = { live: [] as T[], old: [] as T[], expired: [] as T[] };
  for (const item of [...items].sort((a, b) => byProjectStart(a.p, b.p))) {
    const group = item.p.expired ? groups.expired : earlier(item) ? groups.old : groups.live;
    group.push(item);
  }
  return groups;
}

export const QUIET_DAYS = 3;

/** 侧栏更早的专项：用全体成员判断活跃度，归档只隐藏话题，不改变专项分区；置顶的专项永不自动归入更早的专项。 */
export function isEarlierProject(p: SnapshotProject, members: SnapshotTopic[], qKeys: ReadonlySet<string>, now: number): boolean {
  if (isPinnedProject(p)) return false;
  const active = members.some((t: SnapshotTopic) => isWaiting(t) || qKeys.has(t.key) || isStopped(t, now) || isRunning(t));
  const last = Math.max(p.updated_at, ...members.map((t: SnapshotTopic) => t.updated_at));
  return !active && !isHalted(p) && (['做完', '收起', '已取消'].includes(p.status) || now - last > QUIET_DAYS * 86400);
}

/** 专项名下面那行灰字：目标；没写目标时用 Covey 给的一句状态说明（有问题等你回答、没有新的事）。
 * 停住的不用：原因已经在胶囊上（停住了 · token 用完了），你自己停的那句是内部的“主人停止”，不给人看 */
export const projectNote = (p: Pick<SnapshotProject, 'goal' | 'status' | 'status_reason'>): string =>
  (p.goal || (p.status === '停住' ? '' : p.status_reason) || '').replace(/^\s*目标\s*[:：]\s*/u, '');

/* ---- 要你处理（T647 P0-2）：看板、侧栏角标、手机标签栏共用这一个数，口径同 covey core/board_read.py Asks ----
 * - 等你：每个话题一件，有题在等或在等你点开始的；管家、负责人的题也算（要你定的事谁问都进等你）；
 * - 停住了：普通话题最新一轮停住了（跟看板分组走：看过 12 小时、点了“不管了”的不算），加上护栏停住的专项；
 * - 可能卡住：普通话题在做、可能卡住（Covey 已除去在等命令跑完的）。
 * 「不管了」（以前网页上只记在本机的“先放着”，P1-C3 并过来了）告诉 Covey 把话题从看板拿掉，Covey 推回 board 为空，这里就不算了。 */
export interface Asks {
  waiting: SnapshotTopic[];
  stopped: SnapshotTopic[];
  stuck: SnapshotTopic[];
  /** 护栏停住的专项：算进停住了 */
  projects: SnapshotProject[];
}

export function asks(snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>, now: number): Asks {
  const qKeys = new Set<string>(snap.questions.map((q) => q.topic_key));
  const waits = (t: SnapshotTopic): boolean => isWaiting(t) || qKeys.has(t.key);
  const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic' && !t.archived);
  return {
    waiting: snap.topics.filter((t: SnapshotTopic) => !t.archived && waits(t)).sort(byAsked),
    stopped: topics.filter((t: SnapshotTopic) => !waits(t) && isStopped(t, now)).sort(byRecent),
    stuck: topics.filter((t: SnapshotTopic) => !waits(t) && toneOf(t) === 'stuck').sort(byNumberDesc),
    projects: snap.projects.filter(isHalted).sort((a: SnapshotProject, b: SnapshotProject) => b.updated_at - a.updated_at || a.key.localeCompare(b.key)),
  };
}

/** 各状态几件（covey board_read Asks.counts）：护栏停住的专项和停住的话题一起算停住了 */
export const askCounts = (a: Asks): { waiting: number; stopped: number; stuck: number } => ({
  waiting: a.waiting.length,
  stopped: a.stopped.length + a.projects.length,
  stuck: a.stuck.length,
});
/** 要你处理各几件（v34）：Covey 推了算好的（snap.asks，core/board_read.py Asks.counts）就以它为准，跨 24 小时的旧题、刚点过不管了的
 * 那一拍也和飞书一样；旧 Covey 没推时用本地数的（asks）。卡片和列表照旧按本地的话题画 */
export function askNumbers(a: Asks, authority?: SettingsAsks | null): { waiting: number; stopped: number; stuck: number } {
  if (authority && [authority.waiting, authority.stopped, authority.stuck].every((n: number) => Number.isInteger(n) && n >= 0)) {
    return { waiting: authority.waiting, stopped: authority.stopped, stuck: authority.stuck };
  }
  return askCounts(a);
}
export const askSum = (c: { waiting: number; stopped: number; stuck: number }): number => c.waiting + c.stopped + c.stuck;

/* ---- 专项的收尾、停止（v34，同飞书专项卡的停止专项、停住卡的收尾）：什么状态给哪颗；Covey 还会按守卫再核一次 ---- */
/** 收尾：在做、等你的，和停住的（护栏停住、你停的、收起的；Covey 先叫醒负责人收尾） */
export const canFinish = (p: Pick<SnapshotProject, 'status'>): boolean => ['在做', '等你', '停住', '收起'].includes(p.status);
/** 停止：只给在做、等你的（停住了的再停没有意义；护栏停住的问你那张卡在飞书上） */
export const canStop = (p: Pick<SnapshotProject, 'status'>): boolean => ['在做', '等你'].includes(p.status);

/** 停住了的话题（看板、侧栏、专项一览都按它画红点） */
export const stoppedSet = (a: Asks): Set<string> => new Set<string>(a.stopped.map((t: SnapshotTopic) => t.key));

/**
 * 按后端等你顺序（snap.asks.waiting_keys）重排当前网页快照里真实可见的「等你」话题列表：
 * - 优先按后端推送顺序排列，未在其中的可见等你话题按原有 asks().waiting 顺序接后；
 * - 绝不返回快照里不存在或已归档/已关闭的话题；
 * - 过滤掉本页刚发出答题仍在途的 topic（pendingTopicKeys），避免刚答完又跳回原题。
 * - 同时供 FEAT-028 Ctrl/⌘+Shift+J 与 FEAT-030 电脑侧栏「等你」专属区复用，保证两者顺序严格一致。
 */
export function orderedWaitingTopics(
  snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions' | 'asks'>,
  now: number,
  pendingTopicKeys?: ReadonlySet<string>,
): SnapshotTopic[] {
  const visible: SnapshotTopic[] = asks(snap, now).waiting;
  if (!visible.length) return [];
  const byKey = new Map<string, SnapshotTopic>(visible.map((t: SnapshotTopic) => [t.key, t]));
  const ordered: SnapshotTopic[] = [];
  const seen = new Set<string>();
  for (const key of snap.asks?.waiting_keys ?? []) {
    const hit: SnapshotTopic | undefined = byKey.get(key);
    if (hit && !seen.has(key)) {
      seen.add(key);
      ordered.push(hit);
    }
  }
  for (const t of visible) {
    if (!seen.has(t.key)) {
      seen.add(t.key);
      ordered.push(t);
    }
  }
  if (!pendingTopicKeys?.size) return ordered;
  return ordered.filter((t: SnapshotTopic) => !pendingTopicKeys.has(t.key));
}

export type NextWaitingResult =
  | { kind: 'jump'; topic: SnapshotTopic; total: number }
  | { kind: 'stay'; topic: SnapshotTopic; total: number }
  | { kind: 'empty'; total: 0 };

/** 计算 Ctrl/⌘+Shift+J 下一个要跳转的等你话题（先在含 waiting_keys 锚点的队列定位当前话题，即使刚答完被移出等待列表也能顺延到下一条；不在队列中时跳第一个） */
export function nextWaitingTopic(
  snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions' | 'asks'>,
  now: number,
  opts: { currentTopicKey?: string; pendingTopicKeys?: ReadonlySet<string> } = {},
): NextWaitingResult {
  const full: SnapshotTopic[] = orderedWaitingTopics(snap, now);
  const pending: ReadonlySet<string> | undefined = opts.pendingTopicKeys;
  const active: SnapshotTopic[] = pending?.size
    ? full.filter((t: SnapshotTopic) => !pending.has(t.key))
    : full;
  if (!active.length) return { kind: 'empty', total: 0 };
  const currentKey: string = (opts.currentTopicKey ?? '').trim();
  const anchorKeys: string[] = [];
  const seenAnchor = new Set<string>();
  for (const key of snap.asks?.waiting_keys ?? []) {
    if (key && !seenAnchor.has(key)) {
      seenAnchor.add(key);
      anchorKeys.push(key);
    }
  }
  for (const t of full) {
    if (!seenAnchor.has(t.key)) {
      seenAnchor.add(t.key);
      anchorKeys.push(t.key);
    }
  }
  const anchorIdx: number = currentKey ? anchorKeys.indexOf(currentKey) : -1;
  if (anchorIdx < 0) {
    return { kind: 'jump', topic: active[0], total: active.length };
  }
  if (active.length === 1 && active[0].key === currentKey) {
    return { kind: 'stay', topic: active[0], total: 1 };
  }
  const activeByKey = new Map<string, SnapshotTopic>(active.map((t: SnapshotTopic) => [t.key, t]));
  for (let step = 1; step <= anchorKeys.length; step += 1) {
    const hit: SnapshotTopic | undefined = activeByKey.get(anchorKeys[(anchorIdx + step) % anchorKeys.length]);
    if (hit) {
      return { kind: 'jump', topic: hit, total: active.length };
    }
  }
  return { kind: 'jump', topic: active[0], total: active.length };
}

/** 计算等你条目的目标路由：管家进 /butler，专项负责人进 /projects/<project_key>（兜底 /topics/<key>），普通话题进 /topics/<key> */
export function waitingTopicHref(
  t: Pick<SnapshotTopic, 'key' | 'kind' | 'project_key'>,
  projectByKey?: ReadonlyMap<string, Pick<SnapshotProject, 'key'>>,
): string {
  if (t.kind === 'butler') return '/butler';
  if (t.kind === 'lead' && t.project_key && (!projectByKey || projectByKey.has(t.project_key))) {
    return `/projects/${encodeURIComponent(t.project_key)}`;
  }
  return `/topics/${encodeURIComponent(t.key)}`;
}

/** 判断按键是否为全局「跳下一个等你话题」快捷键 Ctrl/⌘+Shift+J（保持纯数据模块零 React 依赖） */
export function isJumpNextWaitingShortcut(
  e: {
    key: string;
    code?: string;
    ctrlKey: boolean;
    metaKey: boolean;
    shiftKey: boolean;
    altKey: boolean;
    repeat?: boolean;
    isComposing?: boolean;
    keyCode?: number;
    defaultPrevented?: boolean;
  },
  composing = false,
): boolean {
  if (e.defaultPrevented || e.repeat || composing || e.isComposing) return false;
  const primaryMod: boolean = (e.metaKey || e.ctrlKey) && !(e.metaKey && e.ctrlKey);
  if (!primaryMod || !e.shiftKey || e.altKey) return false;
  const hasCode: boolean = typeof e.code === 'string' && e.code.length > 0;
  if (e.keyCode === 229 && !hasCode) return false;
  return e.key.toLowerCase() === 'j' || e.code === 'KeyJ';
}

/** 侧栏「等你」区默认展示条数（同置顶区 PIN_SHOWN = 5，绝不只折 1 条） */
export const WAITING_SHOWN = 5;

/** 侧栏「等你」区画几行：不超过 WAITING_SHOWN + 1 个全画，否则画 WAITING_SHOWN 个、其余折叠 */
export const waitingShown = (total: number, open: boolean): number =>
  (open || total <= WAITING_SHOWN + 1 ? total : WAITING_SHOWN);

/**
 * 汇总电脑侧栏「等你」区条目（W51 FEAT-030）：
 * 直接复用 orderedWaitingTopics（同源 asks.waiting / snap.asks.waiting_keys），
 * 与 Ctrl/⌘+Shift+J 顺延顺序严格一致；无等答项时返回空数组（零占位）。
 */
export function selectSideWaitingTopics(
  snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions' | 'asks'>,
  now: number,
): SnapshotTopic[] {
  return orderedWaitingTopics(snap, now);
}

/**
 * 收起窄轨最上方的活跃话题（最多 limit 个，默认 12）：
 * 按 等你（waiting，优先按 waitingOrder 即 waiting_keys 顺序）→ 停住/可能卡住 → 在做/其余热话题 分档，
 * 同档按 T 号倒序，避免低号等待话题被高号在做话题挤出前 12。
 */
export function selectMiniHotTopics(
  topics: readonly SnapshotTopic[],
  isHot: (t: SnapshotTopic) => boolean,
  opts: {
    waitingKeys: ReadonlySet<string>;
    waitingOrder?: ReadonlyMap<string, number>;
    stoppedKeys: ReadonlySet<string>;
    limit?: number;
  },
): SnapshotTopic[] {
  const limit: number = opts.limit ?? 12;
  const rankOf = (t: SnapshotTopic): number => {
    if (opts.waitingKeys.has(t.key) || isWaiting(t)) return 0;
    const tone: ToneKey = toneOf(t);
    if (opts.stoppedKeys.has(t.key) || tone === 'stopped' || tone === 'stuck') return 1;
    return 2;
  };
  const picked: SnapshotTopic[] = topics.filter(
    (t: SnapshotTopic) => !t.archived && (opts.waitingKeys.has(t.key) || isHot(t)),
  );
  picked.sort((a: SnapshotTopic, b: SnapshotTopic) => {
    const ra: number = rankOf(a);
    const rb: number = rankOf(b);
    if (ra !== rb) return ra - rb;
    if (ra === 0 && opts.waitingOrder) {
      const oa: number = opts.waitingOrder.get(a.key) ?? Number.MAX_SAFE_INTEGER;
      const ob: number = opts.waitingOrder.get(b.key) ?? Number.MAX_SAFE_INTEGER;
      if (oa !== ob) return oa - ob;
    }
    return byNumberDesc(a, b);
  });
  return picked.slice(0, limit);
}

export function leadOf(snap: SnapshotResponse, p: SnapshotProject): SnapshotTopic | undefined {
  return (
    snap.topics.find((t: SnapshotTopic) => t.kind === 'lead' && t.key === p.lead_topic_key) ??
    snap.topics.find((t: SnapshotTopic) => t.kind === 'lead' && t.project_key === p.key)
  );
}
export const ownTopics = (snap: SnapshotResponse, p: SnapshotProject): SnapshotTopic[] =>
  snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic' && t.project_key === p.key);

export interface PerTopic {
  seconds: number;
  tokens: number;
}
export interface ProjectMetrics {
  work: number;
  tokens: number;
  cachePct: number | null;
  avgWait: number | null;
  questions: number;
  startedAt: number | null;
  per: Map<string, PerTopic>;
}

export function metrics(rep: ReportResponse | undefined, p: SnapshotProject, topics: SnapshotTopic[] = []): ProjectMetrics {
  const per = new Map<string, PerTopic>();
  let work = 0;
  let tokens = 0;
  let cache = 0;
  let inp = 0;
  let first: number | null = null;
  // 挂进专项的已有话题带着以前的轮次：话题算进专项（专项开始、它加入里晚的那个）以前就结束的不算（和报告、专项卡一致）
  const since: number | null = p.started_at;
  const byKey = new Map<string, SnapshotTopic>(topics.map((t: SnapshotTopic) => [t.key, t]));
  const ours = (x: ReportTurn): boolean => {
    const from: number | null = sinceOf(since, byKey.get(x.topic_key));
    return x.role !== 'owner' && (!from || !x.ended_at || x.ended_at >= from);
  };
  for (const t of (rep?.turns ?? []).filter(ours)) {
    const sec: number = t.seconds || (t.started_at && t.ended_at ? t.ended_at - t.started_at : 0);
    const tok: number = t.usage?.total ?? 0;
    const cur: PerTopic = per.get(t.topic_key) ?? { seconds: 0, tokens: 0 };
    cur.seconds += sec;
    cur.tokens += tok;
    per.set(t.topic_key, cur);
    if (t.kind !== 'lead') work += sec;
    tokens += tok;
    cache += t.usage?.cache_read ?? 0;
    inp += t.usage?.input ?? 0;
    if (t.started_at && (first === null || t.started_at < first)) first = t.started_at;
  }
  // 你答过的题各等了多久（负责人代答、打回原话题、未确认代答与关掉的不算你回得慢）
  const visibleQuestions = (rep?.questions ?? []).filter((q) => !isLeadBounce(q));
  const waits: number[] = visibleQuestions
    .filter((q) => q.asked_at && closedAt(q) && isOwnerClosed(q))
    .map((q) => (closedAt(q) ?? 0) - (q.asked_at ?? 0));
  return {
    work,
    tokens,
    cachePct: cacheShare(cache, inp),
    avgWait: waits.length ? waits.reduce((a: number, b: number) => a + b, 0) / waits.length : null,
    questions: visibleQuestions.length,
    startedAt: p.started_at ?? first,
    per,
  };
}

/** 专项的胶囊：护栏停住的专项先说它自己（红色“停住了 · 原因”，docs/ui.md 2.2）；其余是话题里最急的那件（look 的 PRESSING；
 * 话题按列表里的颜色传进来，负责人按它自己的）；都不急时是专项自己的状态，灰色（你停的写“已停止”） */
export function projectPill(p: SnapshotProject, tones: ToneKey[], lead: SnapshotTopic | undefined): { tone: ToneKey; text: string | undefined } {
  if (isHalted(p)) return { tone: 'stopped', text: haltWords(p) };
  const all: ToneKey[] = lead ? [...tones, toneOf(lead)] : tones;
  const tone: ToneKey = PRESSING.find((k: ToneKey) => all.includes(k)) ?? 'idle';
  return { tone, text: tone === 'idle' ? haltWords(p) : undefined };
}

/** 按状态数话题：要紧的在前、做完在后，已停止、空闲、排队不单列；只留有的 */
const COUNTED: readonly ToneKey[] = ['waiting', 'stopped', 'stuck', 'result', 'running', 'done'];
export function toneCounts(tones: ToneKey[]): [ToneKey, number][] {
  return COUNTED.map((k: ToneKey): [ToneKey, number] => [k, tones.filter((v: ToneKey) => v === k).length]).filter(([, n]) => n > 0);
}

export type { ReportTurn };
