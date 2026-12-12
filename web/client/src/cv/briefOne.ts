/* 专项页的一页简报：按持球方分块——在你手上 / 在负责人手上 / 在跑 / 进展，块里卡得越久越靠前。
 * 只从简报的数据（briefData.ts briefOf）和快照现算，不碰页面；页面在 ProjectBriefOne.tsx，单测在 scripts/brief-one.test.mjs。 */
import type { ChecklistItem, LibraryItem, QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { isDoing, itemName, type ActionView, type Brief, type OwnerRow } from './briefData';
import { ownerSince, ownerTopic } from './progressData';
import {
  compareRunningTopics,
  compareTopicsByRecent,
  openQuestionKeys,
  openQuestionMap,
  selectProjectStatus,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import type { Lane, ReportModel } from './reportData';
import { STATE_RANK, doneOrder, itemState, type ItemState } from './briefLinks';
import { byId } from './progressData';
import { toDate } from './format';

/** 简报里话题与文件资源轨的锚点 ID（旧 /rail 链接和窄屏顶栏快捷入口都跳到这里） */
export const RESOURCES_ID = 'resources';
/** 话题总数不超过该阈值时默认展开全部话题，避免小专项首屏显得空荡 */
export const BRIEF_TOPIC_SMALL_LIMIT = 15;
/** 大专项话题轨默认收起时露出的条数 */
export const BRIEF_TOPIC_PREVIEW = 6;
/** 大专项话题轨展开后的单批上限 */
export const BRIEF_TOPIC_PAGE = 50;
/** 文件轨默认收起时露出的条数 */
export const BRIEF_FILE_PREVIEW = 5;

export type BriefTopicFilter = 'active' | 'all' | 'done';
export type BriefFileKind = 'all' | 'doc' | 'img' | 'data';

export interface BriefTopicItem {
  topic: SnapshotTopic;
  view: SelectedTopicView;
  priority: boolean;
  rank: number;
}

export interface BriefTopicSelection {
  all: BriefTopicItem[];
  filtered: BriefTopicItem[];
  shown: BriefTopicItem[];
  unread: BriefTopicItem[];
  priorityCount: number;
  doneCount: number;
  isSmall: boolean;
  defaultFilter: BriefTopicFilter;
  activeFilter: BriefTopicFilter;
  restCount: number;
  hasMoreInPage: boolean;
}

export interface BriefTopicRailState {
  filterOverridden: boolean;
  showSearch: boolean;
  showFilters: boolean;
  listExpanded: boolean;
  searchTruncatedNote: string;
  canShowAllMatches: boolean;
  canExpandRest: boolean;
  canShowAllTopics: boolean;
  canLoadMore: boolean;
  canCollapse: boolean;
  showFooter: boolean;
}

export interface BriefFileSelection {
  all: LibraryItem[];
  filtered: LibraryItem[];
  counts: Record<BriefFileKind, number>;
}

/** 在你手上的一件：要你做什么、从什么时候等起、按钮去哪 */
export interface YouRow {
  key: string;
  kind: 'item' | 'topic' | 'lead' | 'stopped';
  /** 动词开头的一句：要你做什么 */
  what: string;
  /** 灰字：在哪个动作、哪个话题 */
  where: string;
  since: number;
  /** 去那个话题说（条目只挂一个话题时）；没有就和负责人说 */
  topic?: SnapshotTopic;
  item?: ChecklistItem;
}
/** 在负责人手上的一件：负责人该闭环没闭环 */
export interface LeadRow {
  key: string;
  what: string;
  where: string;
  since: number;
}
/** 在跑的一个话题 */
export interface RunRow {
  topic: SnapshotTopic;
  /** 比自己平均慢很多（这一步已做的时间超过平均每步的 3 倍）：标黄、排前 */
  slow: boolean;
}
type Hold = 'you' | 'lead' | 'run' | 'idle' | 'done';
export interface OneBrief {
  you: YouRow[];
  lead: LeadRow[];
  run: RunRow[];
  /** 没做完的动作（等你、在做、待核对、将要做），做完的另放 */
  open: ActionView[];
  done: ActionView[];
  /** 头部那颗小标：球现在主要在谁手上 */
  hold: Hold;
  holdWords: string;
}

const lastOf = (ts: readonly SnapshotTopic[]): number => ts.reduce((m: number, t: SnapshotTopic) => Math.max(m, t.updated_at || 0), 0);

/** 一个话题是不是比自己平均慢很多：这一步已做的时间是此前平均每步的 3 倍以上，且超过 10 分钟 */
function slowTopic(t: SnapshotTopic): boolean {
  const s = t.progress?.slow_step;
  return !!s && !!s.usual && s.seconds >= 600 && s.seconds >= 3 * s.usual;
}

export function oneBrief(b: Brief, p: Pick<SnapshotProject, 'key' | 'status' | 'lead_topic_key'>, snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  now: number = Date.now() / 1000): OneBrief {
  const qBy: Map<string, QuestionView> = openQuestionMap(snap);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const actName = (n: number): string => b.actions.find((v: ActionView) => v.n === n)?.action.title ?? '';
  const you: YouRow[] = [];
  for (const r of b.owner as OwnerRow[]) {
    if (r.kind === 'item' && r.item) {
      const it: ChecklistItem = r.item;
      you.push({ key: `i:${it.id}`, kind: 'item', what: r.text || itemName(it), where: r.n ? `动作「${actName(r.n)}」` : itemName(it),
        since: ownerSince(it), topic: ownerTopic(it, snap.topics), item: it });
    } else if (r.topic) {
      const q: QuestionView | undefined = qBy.get(r.topic.key);
      you.push({ key: `t:${r.topic.key}`, kind: 'topic', what: q?.questions[0]?.question ? `要你定：${q.questions[0].question}` : r.text || '有事等你定',
        where: r.n ? `动作「${actName(r.n)}」· T${r.topic.number}` : `T${r.topic.number}`, since: q?.asked_at ?? r.topic.updated_at, topic: r.topic });
    }
  }
  // 负责人自己在问你（问题卡）
  const lq: QuestionView | undefined = p.lead_topic_key ? qBy.get(p.lead_topic_key) : undefined;
  if (lq?.questions[0]) you.push({ key: `l:${lq.token}`, kind: 'lead', what: `要你定：${lq.questions[0].question}`, where: '负责人在问', since: lq.asked_at ?? 0 });
  // 停住了的话题：要你决定接着做还是放下。和看板、侧栏、要你处理一个口径（topicText.ts isStopped）：开着看板时只认看板上还挂着的
  // （board 是 stopped；看过 12 小时、点了「不管了」、负责人会被叫醒接手的成员都不算），没开看板时取三天内的。
  // 不能看话题自己的状态：一轮失败、中断过的话题状态一直是停住，几天前的会全被算成在你手上（用户 11-29 看到一个专项「等你 20」）。
  // 已经在等你（有题、在等你）的话题上面按等你收过了，不重复。
  const listed = new Set<string>(you.map((r: YouRow) => r.topic?.key ?? ''));
  for (const t of b.members) {
    if (!listed.has(t.key) && selectTopicView(t, { qKeys, now }).stopped) {
      you.push({ key: `s:${t.key}`, kind: 'stopped', what: '已停住，待决定继续或结束', where: `T${t.number} ${t.title}`, since: t.updated_at, topic: t });
    }
  }
  you.sort((x: YouRow, y: YouRow) => (x.since || Infinity) - (y.since || Infinity));

  const run: RunRow[] = b.members.filter(isDoing).map((t: SnapshotTopic) => ({ topic: t, slow: slowTopic(t) }))
    .sort((x: RunRow, y: RunRow) => Number(y.slow) - Number(x.slow) || (y.topic.number ?? 0) - (x.topic.number ?? 0));

  const lead: LeadRow[] = b.actions.filter((v: ActionView) => v.state === 'check').map((v: ActionView) => ({
    key: `c:${v.action.id}`, what: `「${v.action.title}」话题已结束，待负责人核对`, where: v.topics.length ? `最后是 T${v.topics[0].number}` : '',
    since: lastOf(v.topics) || v.action.at,
  }));
  const openActs: ActionView[] = b.actions.filter((v: ActionView) => v.state !== 'done');
  if (!you.length && !run.length && !lead.length && openActs.length && selectProjectStatus(p).canStop) {
    lead.push({ key: 'stall', what: '没有在做的话题，也未收尾', where: `还有 ${openActs.length} 个动作未做完`, since: lastOf(b.members) });
  }
  lead.sort((x: LeadRow, y: LeadRow) => x.since - y.since);

  const order: Record<string, number> = { owner: 0, check: 1, doing: 2, next: 3 };
  const open: ActionView[] = [...openActs].sort((x: ActionView, y: ActionView) => (order[x.state] ?? 9) - (order[y.state] ?? 9) || x.n - y.n);
  const done: ActionView[] = b.actions.filter((v: ActionView) => v.state === 'done');
  // 一个动作都还没有（刚建、没有成员的专项）不是“已做完”（T1253）
  const empty: boolean = !b.actions.length;
  const hold: Hold = you.length ? 'you' : lead.length ? 'lead' : run.length ? 'run' : open.length || empty ? 'idle' : 'done';
  const holdWords: string = hold === 'you' ? `等你 ${you.length}` : hold === 'lead' ? `待核对 ${lead.length}` : hold === 'run' ? `${run.length} 在做` : hold === 'idle' ? (empty ? '还没开始' : '空闲') : '已做完';
  return { you, lead, run, open, done, hold, holdWords };
}

/** 专项对话最上面那条简报摘要的字（手机）：等你 / 待核对 / 在做 / 做完几个动作；等你、待核对、在做都是 0，
 * 动作也都做完（或还没拆动作）时是空串，那一条不画 */
export function stripWords(b: Pick<Brief, 'actions'>, o: Pick<OneBrief, 'you' | 'lead' | 'run' | 'open' | 'done'>): string {
  if (!o.you.length && !o.lead.length && !o.run.length && !o.open.length) return '';
  return [
    o.you.length ? `等你 ${o.you.length}` : '',
    o.lead.length ? `待核对 ${o.lead.length}` : '',
    o.run.length ? `在做 ${o.run.length}` : '',
    b.actions.length ? `做完 ${o.done.length}/${b.actions.length}` : '',
  ].filter(Boolean).join(' · ') || '空闲';
}

/** 手机专项卡露哪几条动作：按要紧排（等你、待核对、在做、将要做、做完），同样要紧的按动作先后；只露前 PHONE_ACTS 条，all 时全露。
 *  rest 是前 PHONE_ACTS 条以外的条数（收着时写“其余 N 条”，展开了照样给，好画「收起」） */
export const PHONE_ACTS = 3;
const URGENT: Record<ActionView['state'], number> = { owner: 0, check: 1, doing: 2, next: 3, done: 4 };
export function phoneActs(b: Pick<Brief, 'actions'>, all: boolean): { shown: ActionView[]; rest: number } {
  const acts: ActionView[] = [...b.actions].sort((x: ActionView, y: ActionView) => URGENT[x.state] - URGENT[y.state] || x.n - y.n);
  return { shown: all ? acts : acts.slice(0, PHONE_ACTS), rest: Math.max(0, acts.length - PHONE_ACTS) };
}

/** 手机脉络的一组：等你、卡住、在做、待核对、可开始、等待前置、做完、不做了（顺序同电脑前沿卡片的先后），空的组不出现。
 *  做完的按完成先后、最近做完的在上；其余按所在动作、再按条目先后（BriefFlow.tsx PhoneFlow 画成能折起来的一列） */
export interface FlowGroup {
  state: ItemState;
  ids: string[];
}
export function flowGroups(b: Brief): FlowGroup[] {
  const by = new Map<ItemState, string[]>();
  for (const id of b.ctx.items.keys()) {
    const st: ItemState = itemState(b, id);
    by.set(st, [...(by.get(st) ?? []), id]);
  }
  const actN = (id: string): number => b.actions.find((v: ActionView) => v.action.items.includes(id))?.n ?? Number.MAX_SAFE_INTEGER;
  const done: string[] = doneOrder(b);
  return [...by.entries()]
    .sort((x, y) => STATE_RANK[x[0]] - STATE_RANK[y[0]])
    .map(([state, ids]) => ({
      state,
      ids: state === 'done' ? done.filter((id: string) => ids.includes(id)).reverse() : [...ids].sort((x: string, y: string) => actN(x) - actN(y) || byId(x, y)),
    }));
}

/** “2 小时 59 分”“3 天 2 小时”：等了多久，到分钟 */
export function waited(sec: number): string {
  const s: number = Math.max(0, Math.round(sec));
  const d: number = Math.floor(s / 86400);
  const h: number = Math.floor((s % 86400) / 3600);
  const m: number = Math.floor((s % 3600) / 60);
  if (d) return h ? `${d} 天 ${h} 小时` : `${d} 天`;
  if (h) return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  return m ? `${m} 分` : '刚刚';
}

/** 自动那行里的条目编号（c3、c7）换成条目名：页面上不露编号 */
export const named = (text: string, items: readonly ChecklistItem[]): string =>
  text.replace(/\bc(\d+)\b/gu, (m: string) => {
    const it = items.find((x) => x.id === m);
    return it ? `「${itemName(it)}」` : m;
  });

/** 复盘条的数：找你几次（负责人代答几次）、返工几次、等你最久的三次 */
export interface Retro {
  asked: number;
  byLead: number;
  rework: number;
  longest: { sec: number; who: string }[];
}
export function retroOf(model: ReportModel | null): Retro | null {
  if (!model) return null;
  const waits: { sec: number; who: string }[] = model.lanes
    .flatMap((l: Lane) => l.waits.map((w) => ({ sec: w.e - w.s, who: l.lead ? '负责人' : `T${l.label.replace(/^T/u, '')}` })))
    .sort((x, y) => y.sec - x.sec)
    .slice(0, 3);
  return { asked: model.questions.length, byLead: model.leadAnswered, rework: model.reworks.length, longest: waits };
}

/** 去掉目标文案前自带的“目标：”前缀 */
export const cleanGoalText = (goal: string | undefined): string =>
  (goal || '').replace(/^\s*目标\s*[:：]\s*/u, '').trim();

/** 话题轨排序权重：等你 > 停住 > 卡住 > 在做 > 排队 > 有结果没看 > 其余 */
export function briefTopicRank(v: SelectedTopicView): number {
  if (v.waiting) return 0;
  if (v.stopped) return 1;
  if (v.stuck) return 2;
  if (v.doing && !v.queued) return 3;
  if (v.queued) return 4;
  if (v.unreadResult) return 5;
  return 6;
}

/** 简报话题轨统一排序、大小专项默认口径、筛选与搜索 */
export function selectBriefTopics(
  topics: readonly SnapshotTopic[],
  opts: {
    qKeys?: ReadonlySet<string>;
    now?: number;
    live?: boolean;
    filter?: BriefTopicFilter;
    query?: string;
    expanded?: boolean;
    pageLimit?: number;
  } = {},
): BriefTopicSelection {
  const viewOpts = { qKeys: opts.qKeys, now: opts.now, live: opts.live };
  const all: BriefTopicItem[] = topics
    .map((topic: SnapshotTopic): BriefTopicItem => {
      const view: SelectedTopicView = selectTopicView(topic, viewOpts);
      const rank: number = briefTopicRank(view);
      return { topic, view, priority: rank < 6, rank };
    })
    .sort((a: BriefTopicItem, b: BriefTopicItem) => {
      if (a.rank !== b.rank) return a.rank - b.rank;
      if ((a.view.doing || a.view.stuck) && (b.view.doing || b.view.stuck)) {
        return compareRunningTopics(a.topic, b.topic);
      }
      return compareTopicsByRecent(a.topic, b.topic, viewOpts);
    });

  const unread: BriefTopicItem[] = all.filter((x: BriefTopicItem) => x.view.unreadResult);
  const priorityCount: number = all.filter((x: BriefTopicItem) => x.priority).length;
  const doneCount: number = all.length - priorityCount;
  const isSmall: boolean = all.length <= BRIEF_TOPIC_SMALL_LIMIT;
  const query: string = (opts.query ?? '').trim().toLowerCase();

  // 小专项（<= 15）或待看较少（<= 2）默认展示全部（活跃置顶），避免首屏为空
  const defaultFilter: BriefTopicFilter = isSmall || priorityCount <= 2 ? 'all' : 'active';
  const activeFilter: BriefTopicFilter = query ? 'all' : (opts.filter ?? defaultFilter);

  const byFilter: BriefTopicItem[] =
    activeFilter === 'active'
      ? all.filter((x: BriefTopicItem) => x.priority)
      : activeFilter === 'done'
        ? all.filter((x: BriefTopicItem) => !x.priority)
        : all;

  const filtered: BriefTopicItem[] = query
    ? byFilter.filter((x: BriefTopicItem) => {
        const num = String(x.topic.number ?? '');
        return (
          `t${num}`.includes(query) ||
          num.includes(query) ||
          (x.topic.title || '').toLowerCase().includes(query)
        );
      })
    : byFilter;

  const pageLimit: number = opts.pageLimit ?? BRIEF_TOPIC_PAGE;
  const cap: number = query
    ? pageLimit
    : isSmall
      ? filtered.length
      : opts.expanded
        ? pageLimit
        : BRIEF_TOPIC_PREVIEW;
  const shown: BriefTopicItem[] = filtered.slice(0, cap);
  const restCount: number = Math.max(0, filtered.length - shown.length);
  const hasMoreInPage: boolean = Boolean((opts.expanded || query) && filtered.length > cap);

  return {
    all,
    filtered,
    shown,
    unread,
    priorityCount,
    doneCount,
    isSmall,
    defaultFilter,
    activeFilter,
    restCount,
    hasMoreInPage,
  };
}

/** 话题轨控件与底部提示的统一派生：搜索超上限时显式标出剩余匹配并允许展开全部，小专项处于非默认筛选态时露出可清除的筛选条与重置入口 */
export function briefTopicRailState(
  sel: Pick<
    BriefTopicSelection,
    'all' | 'filtered' | 'shown' | 'isSmall' | 'defaultFilter' | 'activeFilter' | 'restCount' | 'hasMoreInPage'
  >,
  opts: { query: string; expanded: boolean },
): BriefTopicRailState {
  const hasQuery: boolean = Boolean(opts.query.trim());
  const filterOverridden: boolean = !hasQuery && sel.activeFilter !== sel.defaultFilter;
  const showSearch: boolean = !sel.isSmall || hasQuery;
  const showFilters: boolean = !sel.isSmall || filterOverridden;
  const listExpanded: boolean = !sel.isSmall && (opts.expanded || hasQuery);

  const searchTruncatedNote: string = hasQuery && sel.hasMoreInPage ? `还有 ${sel.restCount} 条匹配未展示` : '';
  const canShowAllMatches: boolean = hasQuery && sel.hasMoreInPage;
  const canExpandRest: boolean =
    !sel.isSmall && !hasQuery && !opts.expanded && sel.filtered.length > BRIEF_TOPIC_PREVIEW;
  const canShowAllTopics: boolean =
    (!sel.isSmall && !hasQuery && !opts.expanded && !canExpandRest && sel.all.length > sel.shown.length) ||
    (sel.isSmall && filterOverridden && sel.shown.length < sel.all.length);
  const canLoadMore: boolean =
    (hasQuery && sel.hasMoreInPage && sel.restCount > BRIEF_TOPIC_PAGE) ||
    (!sel.isSmall && !hasQuery && opts.expanded && sel.hasMoreInPage);
  const canCollapse: boolean = !sel.isSmall && !hasQuery && opts.expanded && sel.filtered.length > BRIEF_TOPIC_PREVIEW;
  const showFooter: boolean = Boolean(
    searchTruncatedNote || canShowAllMatches || canExpandRest || canShowAllTopics || canLoadMore || canCollapse,
  );

  return {
    filterOverridden,
    showSearch,
    showFilters,
    listExpanded,
    searchTruncatedNote,
    canShowAllMatches,
    canExpandRest,
    canShowAllTopics,
    canLoadMore,
    canCollapse,
    showFooter,
  };
}

/** 简报目标两行截断的展开按钮状态：有背景始终提供背景切换；无背景时按实测溢出（或已展开态）提供全文切换 */
export function briefGoalToggle(opts: {
  hasBg: boolean;
  goalOverflow: boolean;
  open: boolean;
}): { show: boolean; label: string } {
  if (opts.hasBg) {
    return { show: true, label: opts.open ? '收起背景' : '展开背景' };
  }
  if (opts.goalOverflow || opts.open) {
    return { show: true, label: opts.open ? '收起全文' : '展开全文' };
  }
  return { show: false, label: '' };
}

/** 产物文件归类：图表 / 数据 / 报告（默认） */
export function classifyBriefFile(f: Pick<LibraryItem, 'name' | 'kind' | 'link'>): Exclude<BriefFileKind, 'all'> {
  const name: string = f.name || '';
  const link: string = f.link || '';
  if (
    f.kind === 'image' ||
    /\.(png|jpe?g|gif|webp|svg|bmp|ico)$/iu.test(name) ||
    /\.(png|jpe?g|gif|webp|svg)(\?|$)/iu.test(link)
  ) {
    return 'img';
  }
  if (
    /\.(json|jsonl|csv|tsv|xlsx?|parquet|ya?ml|toml|sql|log|xml|zip|tar|gz)$/iu.test(name) ||
    /\.(json|jsonl|csv|tsv|xlsx?)(\?|$)/iu.test(link)
  ) {
    return 'data';
  }
  return 'doc';
}

/** 产物文件按时间倒序排列并按类型筛选 */
export function selectBriefFiles(
  library: readonly LibraryItem[],
  kind: BriefFileKind = 'all',
): BriefFileSelection {
  const secOf = (v: number | string | null | undefined): number => (toDate(v)?.getTime() ?? 0) / 1000;
  const all: LibraryItem[] = library
    .map((f: LibraryItem, i: number) => ({ f, i }))
    .sort((a, b) => secOf(b.f.at) - secOf(a.f.at) || b.i - a.i)
    .map((x) => x.f);
  const counts: Record<BriefFileKind, number> = { all: all.length, doc: 0, img: 0, data: 0 };
  for (const f of all) counts[classifyBriefFile(f)] += 1;
  const filtered: LibraryItem[] = kind === 'all' ? all : all.filter((f: LibraryItem) => classifyBriefFile(f) === kind);
  return { all, filtered, counts };
}

/** 负责人小面板“最近一句”的纯文本预览：去掉 Markdown 记号（**加粗**、`代码`、链接、标题、引用和列表开头），截断后落单的星号也去掉。
 *  不动连字符和下划线：路径、提交号、服务名（llm-queue-gateway）照原样 */
export function plainPreview(text: string): string {
  return (text || '')
    .replace(/```[\s\S]*?```/gu, ' ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/gu, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/gu, '$1')
    .replace(/\*\*(?=\S)([\s\S]+?)(?<=\S)\*\*/gu, '$1')
    .replace(/`([^`\n]+)`/gu, '$1')
    .replace(/^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)/gmu, '')
    .replace(/[*`]+/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
}
