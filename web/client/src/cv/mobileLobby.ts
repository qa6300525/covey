/** 手机一级两标签主界面（消息大厅 + 看板）共用的数据选择、计数口径与短模型名纯函数。
 *  大厅、看板与两标签底栏一律从此模块取计数，确保要处理 / 等你 / 停住与卡住 / 有结果 / 在做 / 置顶去重 100% 自洽。 */
import type { DeliveryLayer, SnapshotProject, SnapshotResponse, SnapshotTopic, TidyData, TidyProposal } from '@shared/api.interface';
import { pinnedTopics } from '@client/src/data/topicPins';
import { plainPreview } from './briefOne';
import { byMember, groupTag, sideGroups, starterWords, type SideGroup } from './groups';
import { byNumberDesc, toneWord, type ToneKey } from './lib';
import { dayKey } from './format';
import { formatModelName } from './modelName';
import { asks, haltWords, isHalted, projectNote, projectPill, type Asks } from './projectData';
import {
  compareRunningTopics,
  compareTopicsByRecent,
  isLeadTopic,
  openQuestionKeys,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectRunningTopics,
  selectTopicDelivery,
  selectTopicSteadyAt,
  selectTopicView,
  selectUnreadResults,
  type DeliveryChipTone,
  type SelectedDeliveryView,
} from './topicSelectors';

export type LobbyFilter = 'all' | 'projects' | 'waiting' | 'running' | 'result';

export const LOBBY_FILTERS: readonly { key: LobbyFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'projects', label: '专项' },
  { key: 'waiting', label: '要处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
];

export interface MobileBoardCounts {
  asks: Asks;
  waiting: SnapshotTopic[];
  stopped: SnapshotTopic[];
  halted: SnapshotProject[];
  stuck: SnapshotTopic[];
  proposals: TidyProposal[];
  unread: SnapshotTopic[];
  running: SnapshotTopic[];
  waitingCount: number;
  stoppedCount: number;
  stuckCount: number;
  stoppedAndStuckCount: number;
  actTotal: number;
  unreadResults: number;
  runningCount: number;
  lobbyUnread: number;
}

interface BoardCountsCache {
  key: string;
  topics: readonly SnapshotTopic[];
  topicsLen: number;
  projects: readonly SnapshotProject[];
  projectsLen: number;
  questions: SnapshotResponse['questions'];
  questionsLen: number;
  tidy: Pick<TidyData, 'proposals'> | null | undefined;
  value: MobileBoardCounts;
}
const boardCountsCache = new WeakMap<object, BoardCountsCache>();

/** 统一计算手机看板、消息大厅与底部两标签角标的各状态清单与计数（按优先级严格去重，单一数据源，同快照复用结果） */
export function computeMobileBoardCounts(
  snap: Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>,
  now: number,
  live: boolean,
  tidy?: Pick<TidyData, 'proposals'> | null,
): MobileBoardCounts {
  const cacheKey: string = `${Math.floor(now)}:${live ? 1 : 0}`;
  const hit: BoardCountsCache | undefined = boardCountsCache.get(snap);
  if (
    hit
    && hit.key === cacheKey
    && hit.tidy === tidy
    && hit.topics === snap.topics
    && hit.topicsLen === snap.topics.length
    && hit.projects === snap.projects
    && hit.projectsLen === snap.projects.length
    && hit.questions === snap.questions
    && hit.questionsLen === snap.questions.length
  ) {
    return hit.value;
  }
  const qKeys: Set<string> = openQuestionKeys(snap);
  const found: Asks = asks(snap, now, tidy);
  const seenKeys = new Set<string>();
  const firstTime = (t: SnapshotTopic): boolean => {
    if (seenKeys.has(t.key)) return false;
    seenKeys.add(t.key);
    return true;
  };
  const takeUnique = (list: readonly SnapshotTopic[]): SnapshotTopic[] => list.filter(firstTime);
  const waiting: SnapshotTopic[] = takeUnique(found.waiting);
  const stopped: SnapshotTopic[] = takeUnique(found.stopped);
  const stuck: SnapshotTopic[] = live ? takeUnique(found.stuck) : [];
  const halted: SnapshotProject[] = found.projects;
  const proposals: TidyProposal[] = found.proposals;
  const dedupedAsks: Asks = { ...found, waiting, stopped, stuck, proposals };
  // 专项按负责人一条进「有结果」：专项里另有话题在跑、负责人在等你也照样算，所以负责人不参与去重，也不占掉它在「在做」里的位置
  const unread: SnapshotTopic[] = selectUnreadResults(snap, { qKeys, now, live })
    .filter((t: SnapshotTopic) => isLeadTopic(t) || firstTime(t));
  const running: SnapshotTopic[] = takeUnique(selectRunningTopics(snap, { qKeys, now, live }));
  const waitingCount: number = waiting.length + proposals.length;
  const stoppedCount: number = stopped.length + halted.length;
  const stuckCount: number = stuck.length;
  const stoppedAndStuckCount: number = stoppedCount + stuckCount;
  const actTotal: number = waitingCount + stoppedAndStuckCount;
  const unreadResults: number = unread.length;
  const runningCount: number = running.length;
  // 底部两标签严格分工去重：「看板」只计要处理（actTotal），「消息」只计互斥的未读新结果（unreadResults），不再重复计入等你/停住项
  const lobbyUnread: number = unreadResults;
  const res: MobileBoardCounts = {
    asks: dedupedAsks,
    waiting,
    stopped,
    halted,
    stuck,
    proposals,
    unread,
    running,
    waitingCount,
    stoppedCount,
    stuckCount,
    stoppedAndStuckCount,
    actTotal,
    unreadResults,
    runningCount,
    lobbyUnread,
  };
  boardCountsCache.set(snap, {
    key: cacheKey,
    topics: snap.topics,
    topicsLen: snap.topics.length,
    projects: snap.projects,
    projectsLen: snap.projects.length,
    questions: snap.questions,
    questionsLen: snap.questions.length,
    tidy,
    value: res,
  });
  return res;
}

export interface LobbyPinnedItem {
  key: string;
  to: string;
  number: number | null;
  title: string;
  tone: ToneKey;
  word: string;
  topic: SnapshotTopic;
  hasDeliveryState?: boolean;
  deliveryLayer?: DeliveryLayer | null;
  deliveryPhase?: string;
  deliveryPhaseTone?: DeliveryChipTone;
  deliveryHeld?: boolean;
  deliveryMeasured?: boolean;
  deliveryTip?: string;
}

export interface LobbyFeedItem {
  key: string;
  /** proposal：整理专项要你定的一条建议，只在「要处理」筛选里出一行，点进看板去定 */
  kind: 'butler' | 'activity' | 'project' | 'topic' | 'proposal';
  to: string;
  name: string;
  preview: string;
  tone: ToneKey;
  word: string;
  at: number;
  unread: number;
  unreadTone?: 'blue' | 'muted';
  avatar?: string;
  number?: number | null;
  topic?: SnapshotTopic;
  project?: SnapshotProject;
  hasDeliveryState?: boolean;
  deliveryLayer?: DeliveryLayer | null;
  deliveryPhase?: string;
  deliveryPhaseTone?: DeliveryChipTone;
  deliveryHeld?: boolean;
  deliveryMeasured?: boolean;
  deliveryTip?: string;
}

export interface LobbyFeedSection {
  key: 'decide' | 'error' | 'live' | 'shipping' | 'other';
  label: string;
  hint: string;
  tone: 'decide' | 'error' | 'live' | 'shipping' | 'other';
  heldCount: number;
  items: LobbyFeedItem[];
}

function lobbyDeliveryFields(dv: SelectedDeliveryView): Pick<
  LobbyFeedItem,
  'hasDeliveryState' | 'deliveryLayer' | 'deliveryPhase' | 'deliveryPhaseTone' | 'deliveryHeld' | 'deliveryMeasured' | 'deliveryTip'
> {
  const out: Pick<
    LobbyFeedItem,
    'hasDeliveryState' | 'deliveryLayer' | 'deliveryPhase' | 'deliveryPhaseTone' | 'deliveryHeld' | 'deliveryMeasured' | 'deliveryTip'
  > = {};
  if (dv.hasDeliveryState) out.hasDeliveryState = true;
  if (dv.layer) out.deliveryLayer = dv.layer;
  if (dv.phase) {
    out.deliveryPhase = dv.phase;
    out.deliveryPhaseTone = dv.phaseTone;
  }
  if (dv.held) out.deliveryHeld = true;
  if (dv.measured !== undefined) out.deliveryMeasured = dv.measured;
  if (dv.tip) out.deliveryTip = dv.tip;
  return out;
}

/** 手机消息页在「要处理」「有结果」筛选下的三层分组：
 *  - 要处理：拆「待拍板」与「报错停住」；
 *  - 有结果：整份无 delivery_state 时返回空数组照旧平铺，不硬猜已生效；带状态时拆「已生效可用」「排队上线中」（held 排最前）及未标注的「其余结果」。 */
export function partitionLobbyFeed(feed: readonly LobbyFeedItem[], filter: LobbyFilter): LobbyFeedSection[] {
  if (filter === 'waiting') {
    const decide: LobbyFeedItem[] = [];
    const error: LobbyFeedItem[] = [];
    for (const item of feed) {
      const isError: boolean = item.deliveryLayer === 'error'
        || (!item.deliveryLayer && (item.tone === 'stopped' || item.tone === 'stuck'));
      if (isError) error.push(item);
      else decide.push(item);
    }
    const sections: LobbyFeedSection[] = [];
    if (decide.length > 0) {
      sections.push({ key: 'decide', label: '待拍板', hint: '等你确认或回答', tone: 'decide', heldCount: 0, items: decide });
    }
    if (error.length > 0) {
      sections.push({ key: 'error', label: '报错停住', hint: '停住了或可能卡住', tone: 'error', heldCount: 0, items: error });
    }
    return sections;
  }
  if (filter === 'result') {
    const live: LobbyFeedItem[] = [];
    const shippingHeld: LobbyFeedItem[] = [];
    const shippingNormal: LobbyFeedItem[] = [];
    const other: LobbyFeedItem[] = [];
    for (const item of feed) {
      if (item.hasDeliveryState && item.deliveryLayer === 'shipping') {
        if (item.deliveryHeld) shippingHeld.push(item);
        else shippingNormal.push(item);
      } else if (item.hasDeliveryState && item.deliveryLayer === 'live') {
        live.push(item);
      } else {
        other.push(item);
      }
    }
    const shipping: LobbyFeedItem[] = [...shippingHeld, ...shippingNormal];
    if (live.length === 0 && shipping.length === 0) return [];
    const sections: LobbyFeedSection[] = [];
    if (live.length > 0) {
      sections.push({ key: 'live', label: '已生效可用', hint: '可直接查看或验收', tone: 'live', heldCount: 0, items: live });
    }
    if (shipping.length > 0) {
      sections.push({
        key: 'shipping',
        label: '排队上线中',
        hint: '在合入、测试或发布路上',
        tone: 'shipping',
        heldCount: shippingHeld.length,
        items: shipping,
      });
    }
    if (other.length > 0) {
      sections.push({ key: 'other', label: '其余结果', hint: '未附交付阶段', tone: 'other', heldCount: 0, items: other });
    }
    return sections;
  }
  return [];
}

export interface LobbyFilterCounts {
  projects: number;
  waiting: number;
  running: number;
  result: number;
}

export interface MobileLobbyView {
  counts: MobileBoardCounts;
  filterCounts: LobbyFilterCounts;
  pinned: LobbyPinnedItem[];
  feed: LobbyFeedItem[];
  earlierProjects: LobbyFeedItem[];
  groups: SideGroup[];
}

/** 换筛选或刚挂上时先画这么多行（约两屏），其余等这一帧画出来后在可打断的过渡里补齐：几百行一次全画要占住主线程几百毫秒 */
export const LOBBY_FIRST_ROWS = 24;

export interface LobbyRowsShown {
  /** 「全部」里排在话题前面的管家、全部动态、专项行（没截过的全量） */
  allHead: LobbyFeedItem[];
  headFeed: LobbyFeedItem[];
  topicFeed: LobbyFeedItem[];
  /** 其余筛选画的行 */
  shownFeed: LobbyFeedItem[];
  /** 只画了前一段：排在长列表后面的几节（历史专项、群聊、底部链接）等补齐了再出 */
  truncated: boolean;
}

/** 这一档筛选这一帧画哪些行：allRows（整张列表已放开）之前只画前 LOBBY_FIRST_ROWS 行 */
export function lobbyRowsShown(view: Pick<MobileLobbyView, 'feed' | 'earlierProjects'>, filter: LobbyFilter, allRows: boolean): LobbyRowsShown {
  const { feed, earlierProjects } = view;
  const allHead: LobbyFeedItem[] = filter === 'all' ? feed.filter((item: LobbyFeedItem) => item.kind !== 'topic') : [];
  const allTopics: LobbyFeedItem[] = filter === 'all' ? feed.filter((item: LobbyFeedItem) => item.kind === 'topic') : [];
  const total: number = feed.length + (filter === 'projects' ? earlierProjects.length : 0);
  const truncated: boolean = !allRows && total > LOBBY_FIRST_ROWS;
  const cap: number = truncated ? LOBBY_FIRST_ROWS : Number.POSITIVE_INFINITY;
  return {
    allHead,
    headFeed: allHead.slice(0, cap),
    topicFeed: allTopics.slice(0, Math.max(0, cap - allHead.length)),
    shownFeed: feed.slice(0, cap),
    truncated,
  };
}

/** 估算大厅单张卡片高度（单行标题实高 69–70px，双行 88–89px；跨日时间戳更宽，折行阈值收紧），降低虚拟列表滚动时的高度修正抖动 */
export function estimateLobbyRowHeight(item: Pick<LobbyFeedItem, 'name'> & { at?: number }, now?: number): number {
  const title: string = item.name || '';
  const hasDatePrefix: boolean = Boolean(item.at && now && dayKey(item.at) !== dayKey(now));
  const limit: number = hasDatePrefix ? 18 : 24;
  let units = 0;
  for (let i = 0; i < title.length; i += 1) {
    units += title.charCodeAt(i) > 0x7f ? 2 : 1;
    if (units > limit) return 88;
  }
  return 70;
}

/** 大厅行（React.memo）的比较：除 item 外的入参逐个 ===，item 按字段浅比较。快照刷新后 buildMobileLobby 给每行新建对象，
 *  只要这一行的字段（话题、专项沿用快照里没变的同一个对象）都没变就不重画 */
export function sameLobbyRow<P extends { item: object }>(a: P, b: P): boolean {
  const ra = a as Record<string, unknown>;
  const rb = b as Record<string, unknown>;
  let paCount = 0;
  for (const k in ra) {
    paCount += 1;
    if (k !== 'item' && ra[k] !== rb[k]) return false;
  }
  let pbCount = 0;
  for (const _ in rb) pbCount += 1;
  if (paCount !== pbCount) return false;
  const ia = a.item as Record<string, unknown>;
  const ib = b.item as Record<string, unknown>;
  if (ia === ib) return true;
  let iaCount = 0;
  for (const k in ia) {
    iaCount += 1;
    if (ia[k] !== ib[k]) return false;
  }
  let ibCount = 0;
  for (const _ in ib) ibCount += 1;
  return iaCount === ibCount;
}

/** computeMobileBoardCounts 数进去的事，按筛选分三组：要处理（等你、停住了、可能卡住、护栏停住的专项 `project:<key>`、
 *  整理建议 `proposal:<id>`）、在做、有结果。 */
interface LobbyCounted {
  act: ReadonlySet<string>;
  running: ReadonlySet<string>;
  unread: ReadonlySet<string>;
}

/** 一行进不进某个筛选，看它代表的事（stands）有没有被数进那一组：管家行代表管家本人，专项行代表它的负责人和护栏停住的
 *  专项自己，话题行代表话题本身。子话题有自己的行，专项胶囊上汇总来的卡住、在做不再让专项行进筛选：以前专项行和
 *  子话题行各算一次，筛选标签写「要处理 2」，顶上和底栏「看板」写 1。 */
function inLobbyFilter(
  item: Pick<LobbyFeedItem, 'kind'>,
  stands: readonly string[],
  filter: LobbyFilter,
  counted: LobbyCounted,
): boolean {
  if (filter === 'all') return true;
  if (filter === 'projects') return item.kind === 'project';
  const set: ReadonlySet<string> = filter === 'waiting' ? counted.act : filter === 'running' ? counted.running : counted.unread;
  return stands.some((k: string) => set.has(k));
}

const CHILD_FLAG_TONES: ReadonlySet<ToneKey> = new Set<ToneKey>(['waiting', 'stopped', 'stuck']);

/** 专项胶囊的等你、停住了、可能卡住来自子话题时，专项行的预览直接说是哪几个话题，
 *  不把负责人上一轮（可能早已结束）的摘要配在「可能卡住」旁边。 */
function flaggedTopicsWords(list: readonly SnapshotTopic[], tone: ToneKey): string {
  const word: string = toneWord(tone);
  const code = (t: SnapshotTopic): string => (t.number ? `T${t.number}` : t.title);
  const [first] = list;
  if (list.length === 1) return first.number ? `T${first.number} ${word} · ${first.title}` : `${first.title} ${word}`;
  const shown: string = list.slice(0, 2).map(code).join('、');
  return list.length > 2 ? `${shown} 等 ${list.length} 个话题${word}` : `${shown} ${word}`;
}

/** 专项合并成一条「有结果」时，预览说是哪个话题做完了 */
function resultWords(t: SnapshotTopic): string {
  return t.number ? `T${t.number} ${toneWord('result')} · ${t.title}` : `${t.title} ${toneWord('result')}`;
}

function urgencyRank(tone: ToneKey): number {
  if (tone === 'waiting') return 0;
  if (tone === 'stopped') return 1;
  if (tone === 'stuck') return 2;
  if (tone === 'result') return 3;
  if (tone === 'running') return 4;
  if (tone === 'queued') return 5;
  return 6;
}

function topicPreview(t: SnapshotTopic, projectMap: ReadonlyMap<string, SnapshotProject>): string {
  const proj: SnapshotProject | undefined = t.project_key ? projectMap.get(t.project_key) : undefined;
  const body: string = plainPreview(t.latest || '') || t.progress?.phase || '';
  const parts: string[] = [
    proj?.title ?? '',
    groupTag(t),
    byMember(t) ? starterWords(t) : '',
    body,
  ].filter((x: string) => x.length > 0);
  return parts.join(' · ') || '还没有新消息';
}

/** 构造手机一级「消息大厅」视图：置顶纵排去重 + 管家/活跃专项/普通话题统一流 + 更早的专项折叠 + 群聊 */
export function buildMobileLobby(
  snap: SnapshotResponse,
  now: number,
  live: boolean,
  filter: LobbyFilter = 'all',
  pinnedKeysOverride?: ReadonlySet<string>,
  tidy?: Pick<TidyData, 'proposals'> | null,
): MobileLobbyView {
  const counts: MobileBoardCounts = computeMobileBoardCounts(snap, now, live, tidy);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const unreadKeySet = new Set<string>(counts.unread.map((t: SnapshotTopic) => t.key));
  const topicOpts = { qKeys, now, live };
  const projectMap = new Map<string, SnapshotProject>(snap.projects.map((p: SnapshotProject) => [p.key, p]));
  // 单遍索引全部话题：避免专项循环内 O(P×T) 重复扫表和整表排序找最新项
  const plainTopics: SnapshotTopic[] = [];
  const topicsByProject = new Map<string, SnapshotTopic[]>();
  const resultTopicByProject = new Map<string, SnapshotTopic>();
  const leadByKey = new Map<string, SnapshotTopic>();
  const leadByProject = new Map<string, SnapshotTopic>();
  let butlerTopic: SnapshotTopic | undefined;
  let latestLoose: SnapshotTopic | undefined;
  let latestGlobal: SnapshotTopic | undefined;
  for (const t of snap.topics) {
    if (snap.butler_key && t.key === snap.butler_key) butlerTopic = t;
    if (!t.chat && (!latestGlobal || t.updated_at > latestGlobal.updated_at)) {
      latestGlobal = t;
    }
    if (t.kind === 'lead') {
      leadByKey.set(t.key, t);
      if (t.project_key && !leadByProject.has(t.project_key)) leadByProject.set(t.project_key, t);
    } else if (t.kind === 'topic') {
      plainTopics.push(t);
      if (t.project_key) {
        let arr: SnapshotTopic[] | undefined = topicsByProject.get(t.project_key);
        if (!arr) {
          arr = [];
          topicsByProject.set(t.project_key, arr);
        }
        arr.push(t);
        if (t.board === 'result' && !resultTopicByProject.has(t.project_key)) {
          resultTopicByProject.set(t.project_key, t);
        }
      } else if (!t.chat && (!latestLoose || t.updated_at > latestLoose.updated_at)) {
        latestLoose = t;
      }
    }
  }

  const rawPinned: SnapshotTopic[] = pinnedKeysOverride
    ? plainTopics.filter((t: SnapshotTopic) => pinnedKeysOverride.has(t.key))
        .sort((a: SnapshotTopic, b: SnapshotTopic) => (a.pinned_at ?? Number.MAX_SAFE_INTEGER) - (b.pinned_at ?? Number.MAX_SAFE_INTEGER) || compareTopicsByRecent(a, b, topicOpts))
    : pinnedTopics(plainTopics);

  const pinned: LobbyPinnedItem[] = rawPinned.map((t: SnapshotTopic): LobbyPinnedItem => {
    const view = selectTopicView(t, { qKeys, now, live });
    return {
      key: t.key,
      to: `/topics/${encodeURIComponent(t.key)}`,
      number: t.number,
      title: t.title,
      tone: view.tone,
      word: view.word,
      topic: t,
      ...lobbyDeliveryFields(selectTopicDelivery(t, { tone: view.tone })),
    };
  });

  // 「全部」模式下置顶项单独钉在顶部并从下方会话流严格去重；按状态筛选时不展示置顶区，直接在筛选流内显示所有命中项
  const dedupKeys = new Set<string>(filter === 'all' ? pinned.map((p: LobbyPinnedItem) => p.key) : []);
  const feed: LobbyFeedItem[] = [];
  const earlierProjects: LobbyFeedItem[] = [];
  // 筛选标签上的数和顶上「N 要处理 · N 在做」、底栏「看板」同一口径，都是 counts 里的事数，不是行数；
  // 每件事在对应筛选里都有一行（专项行代表负责人，整理建议各一行），所以标签上的数也等于点开后的行数
  const filterCounts: LobbyFilterCounts = {
    projects: snap.projects.length,
    waiting: counts.actTotal,
    running: counts.runningCount,
    result: counts.unreadResults,
  };
  const counted: LobbyCounted = {
    act: new Set<string>([
      ...[...counts.waiting, ...counts.stopped, ...counts.stuck].map((t: SnapshotTopic) => t.key),
      ...counts.halted.map((p: SnapshotProject) => `project:${p.key}`),
      ...counts.proposals.map((p: TidyProposal) => `proposal:${p.id}`),
    ]),
    running: new Set<string>(counts.running.map((t: SnapshotTopic) => t.key)),
    unread: unreadKeySet,
  };

  // 1. 管家（方案 B：纯管家自身及直管独立话题摘要，不被无关专项负责人污染；未读数优先用跨端 room_unread.butler）
  if (snap.butler_key) {
    const bt: SnapshotTopic | undefined = butlerTopic;
    if (bt) {
      const bv = selectTopicView(bt, { qKeys, now, live });
      const looseView = latestLoose ? selectTopicView(latestLoose, topicOpts) : null;
      const looseEchoable: boolean = Boolean(
        latestLoose
        && looseView
        && (looseView.unreadResult || looseView.waiting || looseView.stopped || looseView.tone === 'done'),
      );
      const looseHint: string = latestLoose
        ? `${latestLoose.number ? `T${latestLoose.number} ` : ''}${plainPreview(latestLoose.latest || latestLoose.title)}`
        : '';
      const useLooseAsNewer: boolean = Boolean(looseEchoable && latestLoose && latestLoose.updated_at > bt.updated_at && looseHint);
      const preview: string = useLooseAsNewer
        ? looseHint
        : plainPreview(bt.latest || '')
          || looseHint
          || '一对一交代任务或查看直管独立话题';
      const roomButlerUnread: number = snap.room_unread?.butler ?? 0;
      const unread: number = Math.max(roomButlerUnread, bv.waiting ? 1 : 0);
      const item: LobbyFeedItem = {
        key: `butler:${bt.key}`,
        kind: 'butler',
        to: '/butler',
        name: '管家',
        preview,
        tone: bv.tone,
        word: bv.word,
        at: useLooseAsNewer && latestLoose ? latestLoose.updated_at : bt.updated_at,
        unread,
        unreadTone: 'blue',
        avatar: 'butler',
        topic: bt,
        ...lobbyDeliveryFields(selectTopicDelivery(bt, { tone: bv.tone })),
      };
      if (inLobbyFilter(item, [bt.key], filter, counted)) feed.push(item);
    }
  }

  // 1b. 全部动态（方案 B：固定紧贴「管家」下方；全局最新摘要 + 浅灰中性未读数，绝不叠加到底栏「消息」红点）
  if (filter === 'all') {
    const activityUnread: number = snap.room_unread?.activity ?? 0;
    let activityPreview = '查看管家、负责人与话题全部动态';
    if (latestGlobal) {
      const snippet: string = plainPreview(latestGlobal.latest || '') || latestGlobal.title;
      if (latestGlobal.kind === 'butler') {
        activityPreview = `管家：${snippet}`;
      } else if (latestGlobal.kind === 'lead') {
        const projTitle: string = latestGlobal.project_key ? (projectMap.get(latestGlobal.project_key)?.title ?? '') : '';
        activityPreview = projTitle ? `${projTitle}负责人：${snippet}` : snippet;
      } else {
        const code: string = latestGlobal.number ? `T${latestGlobal.number}` : latestGlobal.title;
        activityPreview = `${code}：${snippet}`;
      }
    }
    feed.push({
      key: 'activity',
      kind: 'activity',
      to: '/activity',
      name: '全部动态',
      preview: activityPreview,
      tone: 'idle',
      word: '',
      at: latestGlobal?.updated_at ?? 0,
      unread: activityUnread,
      unreadTone: 'muted',
    });
  }

  // 2. 专项（活跃/停住的专项进主流，已结束/已收起进底部折叠区「更早的专项」；排位统一用稳定活跃时刻，屏蔽运行中心跳）
  const activeProjRows: { item: LobbyFeedItem; steady: number }[] = [];
  const earlierProjRows: { item: LobbyFeedItem; steady: number }[] = [];
  const statusFilter: boolean = filter === 'waiting' || filter === 'running' || filter === 'result';
  for (const p of snap.projects) {
    const st = selectProjectStatus(p);
    const topics: SnapshotTopic[] = topicsByProject.get(p.key) ?? [];
    const views = topics.map((x: SnapshotTopic) => ({ topic: x, view: selectTopicView(x, topicOpts) }));
    const lead: SnapshotTopic | undefined = (p.lead_topic_key ? leadByKey.get(p.lead_topic_key) : undefined) ?? leadByProject.get(p.key);
    const leadView = lead ? selectTopicView(lead, topicOpts) : null;
    const pill = projectPill(
      p,
      views.map((x) => x.view.tone),
      lead,
      topicOpts,
    );
    let unreadTopics = leadView?.unreadResult ? 1 : 0;
    let waitingTopics = leadView && leadView.waiting ? 1 : 0;
    let latestAt: number = Math.max(p.updated_at, lead?.updated_at ?? 0);
    for (const x of views) {
      if (x.view.unreadResult) unreadTopics += 1;
      if (x.view.waiting) waitingTopics += 1;
      if (x.topic.updated_at > latestAt) latestAt = x.topic.updated_at;
    }
    const leadRoomUnread: number = snap.room_unread?.[`lead:${p.key}`] ?? 0;
    const unread: number = Math.max(waitingTopics + unreadTopics + (isHalted(p) ? 1 : 0), leadRoomUnread);
    const steady: number = selectProjectSteadyAt(p, lead, topics, topicOpts);
    const isEarlier: boolean = st.finished || st.cancelled || st.folded || st.ownerStopped;
    const isHistorical: boolean = isEarlier && !isHalted(p);
    // 胶囊是子话题的异常（负责人自己不是这个状态）时，预览说是哪几个话题
    const flagged: SnapshotTopic[] = !isHalted(p) && CHILD_FLAG_TONES.has(pill.tone) && leadView?.tone !== pill.tone
      ? views.filter((x) => x.view.tone === pill.tone).map((x) => x.topic).sort(byNumberDesc)
      : [];
    // 有做完没看的话题时预览说是哪个；在「有结果」筛选里它排在子话题的等你、停住前面（这一行是因为它才在这里）
    const result: SnapshotTopic | undefined = leadView?.unreadResult ? resultTopicByProject.get(p.key) : undefined;
    const preview: string = isHalted(p)
      ? haltWords(p)
      : result && filter === 'result'
        ? resultWords(result)
        : flagged.length
          ? flaggedTopicsWords(flagged, pill.tone)
          : result
            ? resultWords(result)
            : plainPreview(lead?.latest || '') || projectNote(p) || (topics.length ? `${topics.length} 个话题` : isHistorical ? '查看专项记录' : '点开和负责人说');
    const histTone: ToneKey = st.finished ? 'done' : st.cancelled || st.ownerStopped ? 'cancelled' : 'idle';
    const rowTone: ToneKey = isHistorical ? histTone : pill.tone;
    const projDelivery = isHalted(p)
      ? { deliveryLayer: 'error' as const }
      : filter === 'result' && result
        ? lobbyDeliveryFields(selectTopicDelivery(result, { fallbackTopic: lead, tone: 'result' }))
        : filter === 'waiting'
          ? lobbyDeliveryFields(selectTopicDelivery(lead, { tone: leadView?.tone ?? rowTone }))
          : result && !leadView?.waiting && !leadView?.stopped && !leadView?.stuck
            ? lobbyDeliveryFields(selectTopicDelivery(result, { fallbackTopic: lead, tone: rowTone }))
            : lobbyDeliveryFields(selectTopicDelivery(lead, { fallbackTopic: result, tone: rowTone }));
    const item: LobbyFeedItem = {
      key: `project:${p.key}`,
      kind: 'project',
      to: `/projects/${encodeURIComponent(p.key)}`,
      name: p.title,
      preview,
      tone: rowTone,
      word: isHistorical ? (st.haltText || pill.text || toneWord(histTone)) : (pill.text || toneWord(pill.tone)),
      at: latestAt,
      unread,
      avatar: p.avatar,
      project: p,
      ...projDelivery,
    };
    const stands: string[] = [...(lead ? [lead.key] : []), ...(isHalted(p) ? [`project:${p.key}`] : [])];
    // 状态筛选只看这一行代表的事：已结束专项的负责人还有题在等，也在「要处理」里出现
    if ((statusFilter || !isHistorical) && inLobbyFilter(item, stands, filter, counted)) {
      activeProjRows.push({ item, steady });
    } else if (isHistorical) {
      earlierProjRows.push({ item, steady });
    }
  }
  activeProjRows.sort((a, b) =>
    urgencyRank(a.item.tone) - urgencyRank(b.item.tone) || b.steady - a.steady || a.item.key.localeCompare(b.item.key),
  );
  earlierProjRows.sort((a, b) => b.steady - a.steady || a.item.key.localeCompare(b.item.key));
  earlierProjects.push(...earlierProjRows.map((x) => x.item));
  feed.push(...activeProjRows.map((x) => x.item));

  // 3. 普通话题（先按去重与筛选剪枝，命中项才拼预览文案，避免非当前筛选运行多余正则）
  const topicItems: LobbyFeedItem[] = [];
  for (const t of plainTopics) {
    if (dedupKeys.has(t.key)) continue;
    if (!inLobbyFilter({ kind: 'topic' }, [t.key], filter, counted)) continue;
    const tv = selectTopicView(t, topicOpts);
    const isUnreadResult: boolean = unreadKeySet.has(t.key);
    const unread: number = isUnreadResult || tv.waiting || tv.stopped ? 1 : 0;
    topicItems.push({
      key: `topic:${t.key}`,
      kind: 'topic',
      to: `/topics/${encodeURIComponent(t.key)}`,
      name: t.title,
      preview: topicPreview(t, projectMap),
      tone: tv.tone,
      word: tv.word,
      at: t.updated_at,
      unread,
      number: t.number,
      topic: t,
      ...lobbyDeliveryFields(selectTopicDelivery(t, { tone: tv.tone })),
    });
  }
  topicItems.sort((a: LobbyFeedItem, b: LobbyFeedItem) => {
    const rankDiff: number = urgencyRank(a.tone) - urgencyRank(b.tone);
    if (rankDiff !== 0) return rankDiff;
    if ((a.tone === 'running' || a.tone === 'queued' || a.tone === 'stuck') && a.topic && b.topic) {
      return compareRunningTopics(a.topic, b.topic);
    }
    if (b.at !== a.at) return b.at - a.at;
    return a.topic && b.topic ? byNumberDesc(a.topic, b.topic) : a.key.localeCompare(b.key);
  });
  feed.push(...topicItems);

  // 3b. 整理建议：算在「要处理」里（看板同一口径），筛选里每条一行，点进看板去定
  if (filter === 'waiting') {
    for (const pr of counts.proposals) {
      feed.push({
        key: `proposal:${pr.id}`,
        kind: 'proposal',
        to: '/',
        name: pr.headline,
        preview: '整理专项的建议 · 去看板定',
        tone: 'waiting',
        word: toneWord('waiting'),
        at: 0,
        unread: 0,
        deliveryLayer: 'decide',
      });
    }
  }

  // 4. 群聊分组摘要
  const actKeys = new Set<string>(counts.waiting.map((t: SnapshotTopic) => t.key));
  const stopKeys = new Set<string>([...counts.stopped, ...counts.stuck].map((t: SnapshotTopic) => t.key));
  const runKeys = new Set<string>(counts.running.map((t: SnapshotTopic) => t.key));
  const groups: SideGroup[] = sideGroups(
    plainTopics,
    (t: SnapshotTopic) => actKeys.has(t.key),
    (t: SnapshotTopic) => stopKeys.has(t.key),
    (t: SnapshotTopic) => runKeys.has(t.key),
    (t: SnapshotTopic) => selectTopicSteadyAt(t, topicOpts),
  );

  return { counts, filterCounts, pinned, feed, earlierProjects, groups };
}

/** 手机次行模型短签（375px SE3 与 402px 双钮态不截断）：如 "Opus 5.5" / "Neon" / "GPT-5.2" */
export function shortModelLabel(raw: string | null | undefined): string {
  const formatted: string = formatModelName(raw);
  if (!formatted) return '模型';
  const tail: string = formatted.includes('·')
    ? formatted.split('·').map((s: string) => s.trim()).filter(Boolean).pop() ?? formatted
    : formatted;
  if (/neon/iu.test(tail)) return 'Neon';
  const opus = /\b(opus(?:\s+\d+(?:\.\d+)?)?)/iu.exec(tail);
  if (opus) return opus[1].replace(/^opus/iu, 'Opus');
  const sonnet = /\b(sonnet(?:\s+\d+(?:\.\d+)?)?)/iu.exec(tail);
  if (sonnet) return sonnet[1].replace(/^sonnet/iu, 'Sonnet');
  const haiku = /\b(haiku(?:\s+\d+(?:\.\d+)?)?)/iu.exec(tail);
  if (haiku) return haiku[1].replace(/^haiku/iu, 'Haiku');
  const gpt = /\b(GPT-\d+(?:\.\d+)?)/iu.exec(tail);
  if (gpt) return gpt[1].toUpperCase();
  const gemini = /\b(Gemini\s+\d+(?:\.\d+)?(?:\s+\w+)?)/iu.exec(tail);
  if (gemini) return gemini[1].replace(/^gemini/iu, 'Gemini');
  return tail.replace(/^Claude\s+/iu, '').trim() || '模型';
}
