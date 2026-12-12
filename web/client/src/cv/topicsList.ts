/** 手机的「话题」页（T1022）：底部标签「话题」打开的一整页，不再是侧栏抽屉滚到「最近话题」那一段（只列不在专项里的、像一层浮着的抽屉）。
 *  全部话题都在这里：先是用户钉住的「置顶」（v59，同侧栏放在要你处理上面），再是「要你处理」「在做」两组（和侧栏、看板同一口径，statusGroups.ts），再是其余话题按最近活动排，专项里的话题也在，
 *  第二行写它属于哪个专项。顶上几个筛选：全部、要你处理、在做、有结果（做完还没看）、群聊；搜索框先按标题和 T 号筛，回车去对话全文搜索。
 *  v61（UI 拍板 U36，样张 A）：群里 @ 机器人开的话题不进“其余话题”，在「群聊」一节里一个群一行（点了是 ?group= 那个群的话题）；
 *  要你处理、在做里照样有它们，第二行先写“# 群名”。
 *  其余话题能按专项分组（一个专项一节，不在专项里的收在最后「独立话题」，专项的先后跟电脑侧栏拖出来的顺序）或平铺成一节；
 *  两种都按侧栏「话题排序」那一项排（sidePrefs.ts，电脑和手机同一份），不另设一套。
 *  纯函数，单测在 scripts/topics-list.test.mjs。 */
import type { DeliveryLayer, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { projectResultTopic, type Asks } from './projectData';
import { statusGroups, type StatusRow } from './statusGroups';
import { plainPreview } from './briefOne';
import { pinnedTopics } from '@client/src/data/topicPins';
import { applySavedOrder, sortSideTopics, type SideTopicSort } from './sidePrefs';
import { byMember, groupSub, groupTag, groupTo, sideGroups, starterWords, type SideGroup } from './groups';
import {
  compareTopicsByRecent,
  isLeadTopic,
  openQuestionKeys,
  selectTopicDelivery,
  selectTopicSteadyAt,
  selectTopicView,
  type DeliveryChipTone,
  type SelectedDeliveryView,
} from './topicSelectors';

/** 点一个话题去哪：管家去大厅，专项负责人去专项的对话，别的去话题页。看板的卡和行、右栏最近交付都用这一个，三种话题的去处不各写一份 */
export const topicPath = (t: Pick<SnapshotTopic, 'key' | 'kind' | 'project_key'>): string => (
  t.kind === 'butler'
    ? '/butler'
    : isLeadTopic(t) && t.project_key
      ? `/projects/${encodeURIComponent(t.project_key)}/chat`
      : `/topics/${encodeURIComponent(t.key)}`
);

export type TopicFilter = 'all' | 'act' | 'running' | 'result' | 'groups';
export const FILTERS: { key: TopicFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'act', label: '要你处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
  { key: 'groups', label: '群聊' },
];

/** 一行：要你处理、在做两组用 statusGroups 的行（管家、负责人、停住的专项也在里面）；其余话题是 kind topic 的行 */
export interface ListRow {
  key: string;
  to: string;
  kind: StatusRow['kind'] | 'group';
  /** 状态点：要你处理、在做沿用组的口径；其余话题按 listTone（调用方给） */
  tone: string;
  title: string;
  sub: string;
  number: number | null;
  avatar?: string;
  /** 右边的时间（秒）：要你处理是等了多久的起点，其余是最近活动；在做的不写 */
  at?: number;
  /** 在做的：第几步/共几步 */
  plan?: string;
  unseen: boolean;
  hasDeliveryState?: boolean;
  deliveryLayer?: DeliveryLayer | null;
  deliveryPhase?: string;
  deliveryPhaseTone?: DeliveryChipTone;
  deliveryHeld?: boolean;
  deliveryMeasured?: boolean;
  deliveryTip?: string;
}

/** 其余话题怎么摆：按专项分组，或平铺成一节 */
export type TopicsLayout = 'project' | 'flat';
export const LAYOUTS: readonly { key: TopicsLayout; label: string }[] = [
  { key: 'project', label: '按专项' },
  { key: 'flat', label: '平铺' },
];

/** 其余话题的摆法和先后。不给 sort 时按最近活动排（旧行为）；projectOrder 是侧栏拖出来的专项顺序 */
export interface ListShape {
  layout?: TopicsLayout;
  sort?: SideTopicSort;
  projectOrder?: readonly string[];
}

export interface ListSection {
  key: 'pinned' | 'act' | 'running' | 'result_live' | 'result_shipping' | 'result_other' | 'recent' | 'found' | 'groups' | 'group' | 'project' | 'loose';
  /** key 是 group、project 时：哪个群、哪个专项（一个一组，React 的 key 用它区分） */
  group?: string;
  label: string;
  heldCount?: number;
  rows: ListRow[];
}

interface TopicsView {
  sections: ListSection[];
  counts: Record<TopicFilter, number>;
}

type Snap = Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>;

function rowDelivery(dv: SelectedDeliveryView, forcedLayer?: DeliveryLayer): Pick<
  ListRow,
  'hasDeliveryState' | 'deliveryLayer' | 'deliveryPhase' | 'deliveryPhaseTone' | 'deliveryHeld' | 'deliveryMeasured' | 'deliveryTip'
> {
  const out: Pick<
    ListRow,
    'hasDeliveryState' | 'deliveryLayer' | 'deliveryPhase' | 'deliveryPhaseTone' | 'deliveryHeld' | 'deliveryMeasured' | 'deliveryTip'
  > = {};
  if (dv.hasDeliveryState) out.hasDeliveryState = true;
  const layer: DeliveryLayer | null = forcedLayer ?? dv.layer;
  if (layer) out.deliveryLayer = layer;
  if (dv.phase) {
    out.deliveryPhase = dv.phase;
    out.deliveryPhaseTone = dv.phaseTone;
  }
  if (dv.held) out.deliveryHeld = true;
  if (dv.measured !== undefined) out.deliveryMeasured = dv.measured;
  if (dv.tip) out.deliveryTip = dv.tip;
  return out;
}

/** 将「要你处理」行拆成「待拍板」与「报错停住」两组（供话题页视觉拆栏） */
export function splitActRows(rows: readonly ListRow[]): { decide: ListRow[]; error: ListRow[] } {
  const decide: ListRow[] = [];
  const error: ListRow[] = [];
  for (const r of rows) {
    if (r.deliveryLayer === 'error') error.push(r);
    else decide.push(r);
  }
  return { decide, error };
}

const fromStatus = (
  r: StatusRow,
  unseen: boolean,
  hideSince: boolean,
  topic: SnapshotTopic | undefined,
  forcedLayer?: DeliveryLayer,
): ListRow => ({
  key: r.key, to: r.to, kind: r.kind, tone: r.tone, title: r.title, sub: r.sub, number: r.number, avatar: r.avatar,
  at: hideSince ? undefined : r.since, plan: r.plan, unseen,
  ...rowDelivery(selectTopicDelivery(topic), forcedLayer),
});

/** T 号或标题里有这几个字（不分大小写）；“t12”“T12”“12”都算 T12 */
export function matches(t: Pick<SnapshotTopic, 'title' | 'number'>, q: string): boolean {
  const s: string = q.trim().toLowerCase();
  if (!s) return true;
  const n: string | null = /^t?(\d+)$/u.exec(s)?.[1] ?? null;
  if (n !== null && t.number !== null && String(t.number) === n) return true;
  return t.title.toLowerCase().includes(s);
}

/** 其余话题一行的第二行：状态词、属于哪个专项（群里的话题是“# 群名”，同事开的再写是谁）、最新一轮的一句话（去掉 Markdown 记号，同负责人小面板的预览） */
export function recentSub(t: SnapshotTopic, projects: readonly SnapshotProject[], word: string): string {
  const p: SnapshotProject | undefined = t.project_key ? projects.find((x: SnapshotProject) => x.key === t.project_key) : undefined;
  const parts: string[] = [word, p?.title ?? '', groupTag(t), byMember(t) ? starterWords(t) : '', plainPreview(t.latest || '')].filter((x: string) => x.length > 0);
  return parts.join(' · ');
}

/**
 * 整页的分组。running 和侧栏一样由调用方给（toneOf 为 running 的普通话题）；toneOf/wordOf 给其余话题上色、写状态词（lib.ts 的 listTone、toneWord）。
 * 有搜索词时只出一组「找到的话题」：所有普通话题里标题或 T 号对得上的，按最近排。
 * shape 管筛选是“全部”时其余话题怎么摆（按专项分组或平铺）、按什么排。
 */
export function topicsView(
  snap: Snap,
  a: Asks,
  running: SnapshotTopic[],
  filter: TopicFilter,
  query: string,
  toneOf: (t: SnapshotTopic) => string,
  wordOf: (t: SnapshotTopic) => string,
  group = '',
  shape: ListShape = {},
): TopicsView {
  const g = statusGroups(a, snap, running);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  const byKey = new Map<string, SnapshotTopic>(snap.topics.map((t: SnapshotTopic) => [t.key, t]));
  const unreadOf = (t: SnapshotTopic | undefined): boolean => (t ? selectTopicView(t, { qKeys }).unreadResult : false);
  const unseenOf = (key: string): boolean => unreadOf(byKey.get(key));
  const act: ListRow[] = g.act.map((r: StatusRow) => {
    const t: SnapshotTopic | undefined = byKey.get(r.key);
    const actLayer: DeliveryLayer = r.kind === 'tidy'
      ? 'decide'
      : r.kind === 'project'
        ? 'error'
        : t && selectTopicView(t, { qKeys }).waiting
          ? 'decide'
          : 'error';
    return fromStatus(r, unseenOf(r.key), false, t, actLayer);
  });
  const run: ListRow[] = g.running.map((r: StatusRow) => {
    const t: SnapshotTopic | undefined = byKey.get(r.key);
    const v = t ? selectTopicView(t, { qKeys }) : null;
    return fromStatus(r, unseenOf(r.key), v ? v.doing && !v.queued : true, t);
  });
  const pins: SnapshotTopic[] = pinnedTopics(topics);
  const listed = new Set<string>([...act, ...run].map((r: ListRow) => r.key).concat(pins.map((t: SnapshotTopic) => t.key)));
  const recentRow = (t: SnapshotTopic): ListRow => ({
    key: t.key, to: `/topics/${encodeURIComponent(t.key)}`, kind: 'topic', tone: toneOf(t), title: t.title,
    sub: recentSub(t, snap.projects, wordOf(t)), number: t.number, at: t.updated_at, unseen: unreadOf(t),
    ...rowDelivery(selectTopicDelivery(t)),
  });
  // 专项合并成一条「有结果」（负责人那一条）：标题写专项名，第二行写做完的是哪个话题，点开进专项页
  const projectResultRow = (t: SnapshotTopic): ListRow => {
    const p: SnapshotProject | undefined = snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
    const done: SnapshotTopic | undefined = p ? projectResultTopic(snap, p) : undefined;
    const what: string = done ? `${done.number ? `T${done.number} ` : ''}${done.title}` : '专项里有话题做完了';
    const dv: SelectedDeliveryView = selectTopicDelivery(done, { fallbackTopic: t, tone: 'result' });
    return {
      key: t.key, to: topicPath(t), kind: 'lead', tone: toneOf(t), title: p?.title ?? t.title, sub: `${wordOf(t)} · ${what}`,
      number: null, avatar: p?.avatar, at: t.updated_at, unseen: true,
      ...rowDelivery(dv),
    };
  };
  // 专项那一节里的行：第二行不再写专项名（节标题就是）
  const projectRow = (t: SnapshotTopic): ListRow => ({ ...recentRow(t), sub: recentSub(t, [], wordOf(t)) });
  const byRecent = (x: SnapshotTopic, y: SnapshotTopic): number => compareTopicsByRecent(x, y, { qKeys });
  // v61：群里的话题按群分（groups.ts sideGroups，要紧的群在前），不进其余话题
  const actKeys = new Set<string>(a.waiting.map((t: SnapshotTopic) => t.key));
  const stopKeys = new Set<string>([...a.stopped, ...a.stuck].map((t: SnapshotTopic) => t.key));
  const runKeys = new Set<string>(running.map((t: SnapshotTopic) => t.key));
  const chats: SideGroup[] = sideGroups(
    topics,
    (t: SnapshotTopic) => actKeys.has(t.key),
    (t: SnapshotTopic) => stopKeys.has(t.key),
    (t: SnapshotTopic) => runKeys.has(t.key),
    (t: SnapshotTopic) => selectTopicSteadyAt(t, { qKeys }),
  );
  const hotOf = (t: SnapshotTopic): boolean => actKeys.has(t.key) || stopKeys.has(t.key) || runKeys.has(t.key);
  const groupRow = (g: SideGroup): ListRow => ({
    key: `g:${g.key}`, to: groupTo(g.key), kind: 'group', tone: g.waiting ? 'waiting' : g.stopped ? 'stopped' : g.running ? 'running' : 'idle',
    title: g.name, sub: groupSub(g, wordOf, hotOf), number: null, at: g.steady || undefined, unseen: g.topics.some((t: SnapshotTopic) => unreadOf(t)),
  });
  const loose: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !listed.has(t.key) && !t.chat);
  const rest: SnapshotTopic[] = shape.sort ? sortSideTopics(loose, shape.sort, { qKeys }) : loose.sort(byRecent);
  const results: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => (t.kind === 'topic' || isLeadTopic(t)) && unreadOf(t)).sort(byRecent);
  const counts: Record<TopicFilter, number> = {
    all: topics.length, act: act.length, running: run.length, result: results.length, groups: topics.filter((t: SnapshotTopic) => !!t.chat).length,
  };
  if (group) {  // 一个群的话题（/topics?group=）：不管筛选和搜索，按最近排
    const g: SideGroup | undefined = chats.find((x: SideGroup) => x.key === group);
    return { sections: [{ key: 'group', group, label: g?.name ?? '群聊', rows: (g?.topics ?? []).map(recentRow) }], counts };
  }
  const q: string = query.trim();
  if (q) {
    const found: ListRow[] = topics.filter((t: SnapshotTopic) => matches(t, q)).sort(byRecent).map(recentRow);
    return { sections: [{ key: 'found', label: '找到的话题', rows: found }], counts };
  }
  if (filter === 'act') return { sections: [{ key: 'act', label: '要你处理', rows: act }], counts };
  if (filter === 'running') return { sections: [{ key: 'running', label: '在做', rows: run }], counts };
  if (filter === 'result') {
    const rows: ListRow[] = results.map((t: SnapshotTopic) => (isLeadTopic(t) ? projectResultRow(t) : recentRow(t)));
    if (!rows.length) return { sections: [{ key: 'recent', label: '有结果，还没看', rows }], counts };
    const liveRows: ListRow[] = [];
    const shippingHeld: ListRow[] = [];
    const shippingNormal: ListRow[] = [];
    const otherRows: ListRow[] = [];
    for (const r of rows) {
      if (r.hasDeliveryState && r.deliveryLayer === 'shipping') {
        if (r.deliveryHeld) shippingHeld.push(r);
        else shippingNormal.push(r);
      } else if (r.hasDeliveryState && r.deliveryLayer === 'live') {
        liveRows.push(r);
      } else {
        otherRows.push(r);
      }
    }
    const shippingRows: ListRow[] = [...shippingHeld, ...shippingNormal];
    if (!liveRows.length && !shippingRows.length) {
      return { sections: [{ key: 'recent', label: '有结果，还没看', rows }], counts };
    }
    const resSections: ListSection[] = [];
    if (liveRows.length) resSections.push({ key: 'result_live', label: '已生效可用', rows: liveRows });
    if (shippingRows.length) {
      resSections.push({
        key: 'result_shipping',
        label: '排队上线中',
        rows: shippingRows,
        ...(shippingHeld.length > 0 ? { heldCount: shippingHeld.length } : {}),
      });
    }
    if (otherRows.length) resSections.push({ key: 'result_other', label: '其余结果', rows: otherRows });
    return { sections: resSections, counts };
  }
  if (filter === 'groups') {
    return { sections: chats.map((g: SideGroup): ListSection => ({ key: 'group', group: g.key, label: g.name, rows: g.topics.map(recentRow) })), counts };
  }
  const sections: ListSection[] = [];
  if (pins.length) sections.push({ key: 'pinned', label: '置顶', rows: pins.map(recentRow) });
  if (act.length) sections.push({ key: 'act', label: '要你处理', rows: act });
  if (run.length) sections.push({ key: 'running', label: '在做', rows: run });
  if (chats.length) sections.push({ key: 'groups', label: '群聊', rows: chats.map(groupRow) });
  if (shape.layout !== 'project') {
    sections.push({ key: 'recent', label: sections.length ? '其余话题' : '全部话题', rows: rest.map(recentRow) });
    return { sections, counts };
  }
  // 按专项分组：rest 已经排好，按专项分桶时保持各自的先后；专项按侧栏顺序，没排过的按最近一个话题的动静
  const byProject = new Map<string, SnapshotTopic[]>();
  const alone: SnapshotTopic[] = [];
  for (const t of rest) {
    const bucket: SnapshotTopic[] | undefined = t.project_key ? byProject.get(t.project_key) : undefined;
    if (bucket) bucket.push(t);
    else if (t.project_key && snap.projects.some((p: SnapshotProject) => p.key === t.project_key)) byProject.set(t.project_key, [t]);
    else alone.push(t);
  }
  const lastOf = (key: string): number => Math.max(...(byProject.get(key) ?? []).map((t: SnapshotTopic) => selectTopicSteadyAt(t, { qKeys })));
  const keys: string[] = applySavedOrder(
    [...byProject.keys()].sort((x: string, y: string) => lastOf(y) - lastOf(x) || x.localeCompare(y)),
    (k: string) => k,
    shape.projectOrder,
    { newFirst: true },
  );
  for (const k of keys) {
    const p: SnapshotProject | undefined = snap.projects.find((x: SnapshotProject) => x.key === k);
    sections.push({ key: 'project', group: k, label: p?.title ?? '专项', rows: (byProject.get(k) ?? []).map(projectRow) });
  }
  if (alone.length || !keys.length) sections.push({ key: 'loose', label: keys.length ? '独立话题' : sections.length ? '其余话题' : '全部话题', rows: alone.map(recentRow) });
  return { sections, counts };
}
