/**
 * 随快照增量复用的预建小写搜索索引（供 ⌘K 快切、搜索页与侧栏筛选复用）：
 * - 条目级 WeakMap<SnapshotTopic, OwnTextCache>：增量快照未变的话题零字符串拼接、零 toLowerCase()；
 * - 快照级索引按 (topics, projects) 引用缓存：一次建好 byKey、byNumber（O(1) T 号直达）、chatKeys、
 *   已排序的 pinned / live / recentTop、预建小写的专项表；
 * - 记忆标题表同样按引用 WeakMap 预建小写索引；
 * - 空态打开 ⌘K 直接切片预建结果，不再对 1,000+ 话题做 O(N log N) 全量排序。
 */
import type {
  MemoryIndex,
  MemoryKind,
  SnapshotProject,
  SnapshotTopic,
} from '@shared/api.interface';
import { searchTerms, type SearchTerm } from '@shared/search';
import { byNumberDesc } from './lib';
import { titleScope, type TitleHit } from './memoryCenter';
import {
  compareRunningTopics,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectTopicActivityAt,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import type { ToneKey } from './look.gen';

export interface IndexedTopic {
  topic: SnapshotTopic;
  key: string;
  number: number | null;
  projectKey: string | null;
  isChat: boolean;
  titleLower: string;
  /** 话题自己的小写拼接串：title + gist.essence + gist.goal + chat.name */
  ownLower: string;
  projectTitle: string;
  projectLower: string;
  /** ownLower + ' ' + projectLower */
  fullLower: string;
  updatedAt: number;
  /** 稳定活跃时刻（运行中话题脱离随心跳刷新的 updated_at） */
  activityAt: number;
  pinnedAt: number;
  tone: ToneKey;
  word: string;
  live: boolean;
  inFlight: boolean;
  sortKey: number;
}

export interface IndexedProject {
  project: SnapshotProject;
  key: string;
  keyLower: string;
  titleLower: string;
  hayLower: string;
  closed: boolean;
  updatedAt: number;
  steadyAt: number;
}

export interface SnapshotSearchIndex {
  topics: readonly IndexedTopic[];
  byKey: ReadonlyMap<string, IndexedTopic>;
  byNumber: ReadonlyMap<number, IndexedTopic>;
  chatKeys: ReadonlySet<string>;
  projectMap: ReadonlyMap<string, SnapshotProject>;
  projectIds: ReadonlySet<string>;
  projects: readonly IndexedProject[];
  /** 已按 pinned_at 排好序的置顶普通话题 */
  pinned: readonly IndexedTopic[];
  /** 已按 sortKey + updatedAt 排好序的活跃普通话题（非置顶） */
  live: readonly IndexedTopic[];
  /** 线性 Top-K 选出的最近非置顶/非活跃普通话题（避免空态全量排序） */
  recentTop: readonly IndexedTopic[];
  /** 全部话题（含管家、负责人）按 key 的 O(1) 映射 */
  allTopicsByKey: ReadonlyMap<string, SnapshotTopic>;
}

interface OwnTextCache {
  titleLower: string;
  ownLower: string;
}

const ownTextCache = new WeakMap<SnapshotTopic, OwnTextCache>();

function getOwnText(t: SnapshotTopic): OwnTextCache {
  let cached: OwnTextCache | undefined = ownTextCache.get(t);
  if (cached) return cached;
  const titleLower: string = t.title.toLowerCase();
  const essence: string = t.gist?.essence ?? '';
  const goal: string = t.gist?.goal ?? '';
  const chatName: string = t.chat?.name ?? '';
  const ownLower: string = (essence || goal || chatName)
    ? `${titleLower} ${essence.toLowerCase()} ${goal.toLowerCase()} ${chatName.toLowerCase()}`
    : titleLower;
  cached = { titleLower, ownLower };
  ownTextCache.set(t, cached);
  return cached;
}

interface CachedProjectText {
  keyLower: string;
  titleLower: string;
  hayLower: string;
  closed: boolean;
}

const projectTextCache = new WeakMap<SnapshotProject, CachedProjectText>();

function getProjectText(p: SnapshotProject): CachedProjectText {
  let cached: CachedProjectText | undefined = projectTextCache.get(p);
  if (cached) return cached;
  const keyLower: string = p.key.toLowerCase();
  const titleLower: string = p.title.toLowerCase();
  const goalLower: string = p.goal ? p.goal.toLowerCase() : '';
  const hayLower: string = goalLower ? `${titleLower} ${goalLower}` : titleLower;
  cached = { keyLower, titleLower, hayLower, closed: selectProjectStatus(p).closed };
  projectTextCache.set(p, cached);
  return cached;
}

/** 线性 Top-K 选择：从数组中取稳定活跃时刻 activityAt 最大的前 k 项，O(N * k)，k ≤ 16 时远快于全量 O(N log N) 排序 */
export function pickTopRecent(
  items: readonly IndexedTopic[],
  k: number,
  skip?: ReadonlySet<string>,
  predicate?: (entry: IndexedTopic) => boolean,
): IndexedTopic[] {
  if (k <= 0) return [];
  const before = (a: IndexedTopic, b: IndexedTopic): boolean => (
    a.activityAt !== b.activityAt ? a.activityAt > b.activityAt : byNumberDesc(a.topic, b.topic) < 0
  );
  const top: IndexedTopic[] = [];
  for (let i = 0; i < items.length; i += 1) {
    const it: IndexedTopic = items[i];
    if (skip?.has(it.key)) continue;
    if (predicate && !predicate(it)) continue;
    if (top.length < k) {
      let pos: number = top.length;
      while (pos > 0 && before(it, top[pos - 1])) pos -= 1;
      top.splice(pos, 0, it);
    } else if (before(it, top[k - 1])) {
      let pos: number = k - 1;
      while (pos > 0 && before(it, top[pos - 1])) pos -= 1;
      top.splice(pos, 0, it);
      top.length = k;
    }
  }
  return top;
}

/** 构建一份完整搜索索引（内部复用条目级 WeakMap，单条变更仅重算变更条目） */
export function buildSearchIndex(
  topics: readonly SnapshotTopic[],
  projects: readonly SnapshotProject[],
  qKeys?: ReadonlySet<string>,
  now?: number,
): SnapshotSearchIndex {
  const projectMap = new Map<string, SnapshotProject>();
  const projectIds = new Set<string>();
  const indexedProjects: IndexedProject[] = [];
  const projectLowerMap = new Map<string, { title: string; lower: string }>();
  const ownByProject = new Map<string, SnapshotTopic[]>();
  const leadByProject = new Map<string, SnapshotTopic>();
  const leadByKey = new Map<string, SnapshotTopic>();

  for (let i = 0; i < projects.length; i += 1) {
    const p: SnapshotProject = projects[i];
    projectMap.set(p.key, p);
    projectIds.add(p.key);
    const pt: CachedProjectText = getProjectText(p);
    projectLowerMap.set(p.key, { title: p.title, lower: pt.titleLower });
  }

  const indexedTopics: IndexedTopic[] = [];
  const byKey = new Map<string, IndexedTopic>();
  const byNumber = new Map<number, IndexedTopic>();
  const chatKeys = new Set<string>();
  const allTopicsByKey = new Map<string, SnapshotTopic>();
  const pinned: IndexedTopic[] = [];
  const liveRaw: IndexedTopic[] = [];
  const viewOpts = { qKeys, now };

  for (let i = 0; i < topics.length; i += 1) {
    const t: SnapshotTopic = topics[i];
    allTopicsByKey.set(t.key, t);
    if (t.chat) chatKeys.add(t.key);
    if (t.kind === 'lead') {
      leadByKey.set(t.key, t);
      if (t.project_key && !leadByProject.has(t.project_key)) leadByProject.set(t.project_key, t);
      continue;
    }
    if (t.kind !== 'topic') continue;
    if (t.project_key) {
      let bucket: SnapshotTopic[] | undefined = ownByProject.get(t.project_key);
      if (!bucket) {
        bucket = [];
        ownByProject.set(t.project_key, bucket);
      }
      bucket.push(t);
    }

    const own: OwnTextCache = getOwnText(t);
    const pMeta = t.project_key ? projectLowerMap.get(t.project_key) : undefined;
    const projectTitle: string = pMeta ? pMeta.title : '';
    const projectLower: string = pMeta ? pMeta.lower : '';
    const fullLower: string = projectLower ? `${own.ownLower} ${projectLower}` : own.ownLower;
    const v: SelectedTopicView = selectTopicView(t, viewOpts);
    const entry: IndexedTopic = {
      topic: t,
      key: t.key,
      number: t.number,
      projectKey: t.project_key,
      isChat: Boolean(t.chat),
      titleLower: own.titleLower,
      ownLower: own.ownLower,
      projectTitle,
      projectLower,
      fullLower,
      updatedAt: t.updated_at,
      activityAt: selectTopicActivityAt(t, viewOpts),
      pinnedAt: t.pinned_at ?? 0,
      tone: v.tone,
      word: v.word,
      live: v.live,
      inFlight: v.doing || v.stuck,
      sortKey: v.sortKey,
    };
    indexedTopics.push(entry);
    byKey.set(t.key, entry);
    if (t.number !== null && !byNumber.has(t.number)) byNumber.set(t.number, entry);
    if (entry.pinnedAt > 0) pinned.push(entry);
    else if (entry.live) liveRaw.push(entry);
  }

  for (let i = 0; i < projects.length; i += 1) {
    const p: SnapshotProject = projects[i];
    const pt: CachedProjectText = getProjectText(p);
    const lead: SnapshotTopic | undefined = (p.lead_topic_key ? leadByKey.get(p.lead_topic_key) : undefined)
      ?? leadByProject.get(p.key);
    const own: SnapshotTopic[] = ownByProject.get(p.key) ?? [];
    indexedProjects.push({
      project: p,
      key: p.key,
      keyLower: pt.keyLower,
      titleLower: pt.titleLower,
      hayLower: pt.hayLower,
      closed: pt.closed,
      updatedAt: p.updated_at,
      steadyAt: selectProjectSteadyAt(p, lead, own, viewOpts),
    });
  }
  indexedProjects.sort((a: IndexedProject, b: IndexedProject) =>
    Number(a.closed) - Number(b.closed) || b.steadyAt - a.steadyAt || a.key.localeCompare(b.key),
  );

  pinned.sort((a: IndexedTopic, b: IndexedTopic) => a.pinnedAt - b.pinnedAt || a.key.localeCompare(b.key));
  liveRaw.sort((a: IndexedTopic, b: IndexedTopic) => {
    if (a.sortKey !== b.sortKey) return a.sortKey - b.sortKey;
    if (a.inFlight && b.inFlight) return compareRunningTopics(a.topic, b.topic);
    return b.activityAt - a.activityAt || byNumberDesc(a.topic, b.topic);
  });

  const taken = new Set<string>();
  for (let i = 0; i < pinned.length && i < 6; i += 1) taken.add(pinned[i].key);
  for (let i = 0; i < liveRaw.length && i < 6; i += 1) taken.add(liveRaw[i].key);
  const recentTop: IndexedTopic[] = pickTopRecent(indexedTopics, 12, taken);

  return {
    topics: indexedTopics,
    byKey,
    byNumber,
    chatKeys,
    projectMap,
    projectIds,
    projects: indexedProjects,
    pinned,
    live: liveRaw,
    recentTop,
    allTopicsByKey,
  };
}

interface SnapshotCacheSlot {
  projects: readonly SnapshotProject[];
  qKeySig: string;
  index: SnapshotSearchIndex;
}

const snapshotIndexCache = new WeakMap<readonly SnapshotTopic[], SnapshotCacheSlot>();

/** 按 (topics, projects, openQuestionKeys) 缓存并复用预建搜索索引 */
export function getSearchIndex(
  topics: readonly SnapshotTopic[],
  projects: readonly SnapshotProject[],
  qKeys?: ReadonlySet<string>,
  now?: number,
): SnapshotSearchIndex {
  const qKeySig: string = qKeys && qKeys.size > 0 ? [...qKeys].sort().join(',') : '';
  const hit: SnapshotCacheSlot | undefined = snapshotIndexCache.get(topics);
  if (hit && hit.projects === projects && hit.qKeySig === qKeySig) {
    return hit.index;
  }
  const index: SnapshotSearchIndex = buildSearchIndex(topics, projects, qKeys, now);
  snapshotIndexCache.set(topics, { projects, qKeySig, index });
  return index;
}

/** 命中判定（零字符串分配，直接比对预建小写字段） */
export function indexedTopicHits(entry: IndexedTopic, terms: readonly SearchTerm[]): boolean {
  let ownHit = false;
  for (let i = 0; i < terms.length; i += 1) {
    const x: SearchTerm = terms[i];
    const numMatch: boolean = x.number !== null && x.number === entry.number;
    if (x.code) {
      if (!numMatch) return false;
      ownHit = true;
      continue;
    }
    if (numMatch) {
      ownHit = true;
      continue;
    }
    if (entry.ownLower.includes(x.text)) {
      ownHit = true;
      continue;
    }
    if (!entry.projectLower || !entry.projectLower.includes(x.text)) return false;
  }
  return ownHit;
}

/** 命中分档：号对上 0，标题打头 1，标题里有 2，别处 3 */
export function indexedTopicTier(entry: IndexedTopic, terms: readonly SearchTerm[]): number {
  for (let i = 0; i < terms.length; i += 1) {
    if (terms[i].number !== null && terms[i].number === entry.number) return 0;
  }
  for (let i = 0; i < terms.length; i += 1) {
    if (!terms[i].code && entry.titleLower.startsWith(terms[i].text)) return 1;
  }
  for (let i = 0; i < terms.length; i += 1) {
    if (!terms[i].code && entry.titleLower.includes(terms[i].text)) return 2;
  }
  return 3;
}

export function indexedTopicInScope(
  entry: IndexedTopic,
  scope: string,
  projectIds: ReadonlySet<string>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') return (!entry.projectKey || !projectIds.has(entry.projectKey)) && !entry.isChat;
  return entry.projectKey === scope;
}

/** 基于预建索引的本地话题搜索（纯 T 号 O(1) 直达，多词零分配扫描 + 小集合排序） */
export function searchTopicsIndexed(
  index: SnapshotSearchIndex,
  terms: readonly SearchTerm[],
  limit: number,
  scope = 'all',
): IndexedTopic[] {
  if (!terms.length || limit <= 0) return [];
  // 纯 T 号查询：O(1) 哈希直达
  if (terms.length === 1 && terms[0].code && terms[0].number !== null) {
    const direct: IndexedTopic | undefined = index.byNumber.get(terms[0].number);
    return direct && indexedTopicInScope(direct, scope, index.projectIds) ? [direct] : [];
  }
  const scored: { entry: IndexedTopic; tier: number }[] = [];
  const list: readonly IndexedTopic[] = index.topics;
  for (let i = 0; i < list.length; i += 1) {
    const entry: IndexedTopic = list[i];
    if (scope !== 'all' && !indexedTopicInScope(entry, scope, index.projectIds)) continue;
    if (!indexedTopicHits(entry, terms)) continue;
    scored.push({ entry, tier: indexedTopicTier(entry, terms) });
  }
  scored.sort((a, b) => {
    if (a.tier !== b.tier) return a.tier - b.tier;
    if (a.entry.sortKey !== b.entry.sortKey) return a.entry.sortKey - b.entry.sortKey;
    const pinDiff: number = Number(b.entry.pinnedAt > 0) - Number(a.entry.pinnedAt > 0);
    if (pinDiff !== 0) return pinDiff;
    if (a.entry.inFlight && b.entry.inFlight) return compareRunningTopics(a.entry.topic, b.entry.topic);
    return b.entry.activityAt - a.entry.activityAt || byNumberDesc(a.entry.topic, b.entry.topic);
  });
  return scored.slice(0, limit).map((x) => x.entry);
}

/** 基于预建索引的本地专项搜索 */
export function searchProjectsIndexed(
  index: SnapshotSearchIndex,
  terms: readonly SearchTerm[],
  limit: number,
): SnapshotProject[] {
  if (!terms.length || limit <= 0 || terms.some((x: SearchTerm) => x.code)) return [];
  const matched: IndexedProject[] = [];
  for (let i = 0; i < index.projects.length; i += 1) {
    const p: IndexedProject = index.projects[i];
    let ok = true;
    for (let j = 0; j < terms.length; j += 1) {
      if (!p.hayLower.includes(terms[j].text)) {
        ok = false;
        break;
      }
    }
    if (ok) matched.push(p);
  }
  const first: string = terms[0].text;
  matched.sort(
    (a: IndexedProject, b: IndexedProject) =>
      Number(b.titleLower.includes(first)) - Number(a.titleLower.includes(first))
      || b.steadyAt - a.steadyAt
      || a.key.localeCompare(b.key),
  );
  return matched.slice(0, limit).map((x: IndexedProject) => x.project);
}

/* ---- 记忆标题表预建小写索引（供 ⌘K 与搜索页共用，与 memoryCenter.searchTitles 同口径） ---- */

type MemoryTitleRow = NonNullable<MemoryIndex['titles']>[number];

const MEMORY_KINDS: readonly MemoryKind[] = ['rule', 'decision', 'note'];

export interface IndexedMemoryTitle {
  raw: MemoryTitleRow;
  code: string;
  title: string;
  key: string;
  kind?: MemoryKind;
  codeLower: string;
  titleLower: string;
  hayLower: string;
}

const memoryIndexCache = new WeakMap<readonly MemoryTitleRow[], readonly IndexedMemoryTitle[]>();

export function getMemorySearchIndex(titles: readonly MemoryTitleRow[]): readonly IndexedMemoryTitle[] {
  const cached: readonly IndexedMemoryTitle[] | undefined = memoryIndexCache.get(titles);
  if (cached) return cached;
  const built: IndexedMemoryTitle[] = [];
  for (let i = 0; i < titles.length; i += 1) {
    const row: MemoryTitleRow = titles[i];
    if (!Array.isArray(row) || row.length < 3) continue;
    const code: string = String(row[0]);
    const title: string = String(row[1]);
    const key: string = String(row[2]);
    const rawKind: unknown = row[3];
    const kind: MemoryKind | undefined = MEMORY_KINDS.includes(rawKind as MemoryKind) ? (rawKind as MemoryKind) : undefined;
    const codeLower: string = code.toLowerCase();
    const titleLower: string = title.toLowerCase();
    built.push({
      raw: row,
      code,
      title,
      key,
      ...(kind ? { kind } : {}),
      codeLower,
      titleLower,
      hayLower: `${codeLower} ${titleLower}`,
    });
  }
  memoryIndexCache.set(titles, built);
  return built;
}

export function searchMemoryIndexed(
  titles: MemoryIndex['titles'] | null | undefined,
  query: string,
  limit = 8,
  projects: ReadonlySet<string> = new Set(),
): TitleHit[] {
  const q: string = query.trim().toLowerCase();
  const terms: SearchTerm[] = searchTerms(query);
  if (!q || !terms.length || !titles?.length) return [];
  const indexed: readonly IndexedMemoryTitle[] = getMemorySearchIndex(titles);
  const scored: { item: IndexedMemoryTitle; rank: number }[] = [];
  for (let i = 0; i < indexed.length; i += 1) {
    const it: IndexedMemoryTitle = indexed[i];
    let rank = -1;
    if (it.codeLower === q) rank = 0;
    else if (it.codeLower.startsWith(q)) rank = 1;
    else if (it.titleLower.startsWith(q)) rank = 2;
    else if (it.titleLower.includes(q)) rank = 3;
    else if (terms.every((x: SearchTerm) => it.hayLower.includes(x.text))) rank = 4;
    if (rank >= 0) scored.push({ item: it, rank });
  }
  scored.sort((a, b) => a.rank - b.rank);
  const out: TitleHit[] = [];
  const cap: number = Math.min(limit, scored.length);
  for (let i = 0; i < cap; i += 1) {
    const it: IndexedMemoryTitle = scored[i].item;
    out.push({
      code: it.code,
      title: it.title,
      key: it.key,
      ...(it.kind ? { kind: it.kind } : {}),
      scope: titleScope(it.raw, projects),
    });
  }
  return out;
}

/* 搜索命中片段的纯文本：服务端按命中位置截一段原文，截到的是 Markdown 源码，
 * 链接写成 [文字](网址)、图片写成 ![说明](网址)，片段开头还常常从链接中间截起（“档](https://…) 走”）。
 * 照读者看到的样子只留文字：链接和图片留方括号里的字，截断的半截链接去掉网址那段（片段也可能从网址中间截起：“le.com/docs) 走”）；
 * 表格行的竖线和分隔线换成空格；再去掉强调、代码、标题、引用这几种记号，和字体里没有字形、只会画成豆腐块（▯、□ 一类方框）的字符：
 * 控制字符、零宽字符、私用区、替换字符 U+FFFD、方框本身 U+25AF。 */
const MD_IMAGE = /!\[([^\]\n]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/gu;
const MD_LINK = /\[([^\]\n]*)\]\([^)\s]*(?:\s+"[^"]*")?\)/gu;
/** 片段从链接中间截起：开头没有配对 [ 的“文字](网址)”，留文字 */
const MD_HEAD_LINK = /^([^[\n]*?)\]\([^)\s]*\)/u;
/** 片段从网址中间截起：开头一串带 / 的、以 ) 收尾的网址尾巴 */
const MD_HEAD_URL = /^[^\s()[\]]*\/[^\s()[\]]*\)/u;
/** 片段截在链接网址中间：结尾“[文字](https://exa”，留文字 */
const MD_TAIL_LINK = /!?\[([^\]\n]*)\]\([^)\s]*$/u;
const MD_MARKS = /[*`#>]+/gu;
const MD_TABLE = /\s*\|\s*|:?-{3,}:?/gu;
const TOFU = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u200B-\u200F\u2060-\u2064\uFEFF\uE000-\uF8FF\uFFFD\u25AF]/gu;

export function snippetText(raw: string): string {
  return raw
    .replace(MD_IMAGE, '$1')
    .replace(MD_LINK, '$1')
    .replace(MD_HEAD_LINK, '$1')
    .replace(MD_HEAD_URL, '')
    .replace(MD_TAIL_LINK, '$1')
    .replace(MD_MARKS, '')
    .replace(MD_TABLE, ' ')
    .replace(TOFU, '')
    .replace(/[ \t]{2,}/gu, ' ')
    .trim();
}
