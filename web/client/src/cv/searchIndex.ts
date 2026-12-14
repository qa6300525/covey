/**
 * W50 UI-A4：基于本地快照的 0ms ⌘K 命令面板索引与过滤内核。
 * - 条目级 WeakMap 缓存小写检索串，快照高频轮询下未变话题零重复拼接；
 * - 快照级索引缓存 (topics, projects, questions, peersSig)，空态打开 O(1) 切片；
 * - 完整覆盖普通话题、专项、@负责人作用域、常用页面与 T246 远端节点徽标；
 * - ⌘1–9 快捷键安全门禁：仅在命令面板打开时或 PWA 独立窗口中拦截，不抢 Chrome 标签页快捷键。
 */
import type {
  QuestionView,
  SearchHit,
  SnapshotProject,
  SnapshotTopic,
} from '@shared/api.interface';
import {
  topicNodeInfo,
  type PeerInfo,
  type TopicNodeInfo,
} from '@client/src/api/peer';
import { isPinned } from '@client/src/data/topicPins';
import { byNumberDesc, TONE_RANK, toneWord, type ToneKey } from './lib';
import { byProjectStart, isHalted, ordinaryProject } from './projectData';
import { listTone } from './topicText';

/** 检索作用域：all 全部负责人，butler 管家直管话题，其余为专项 project.key */
export type QuickScope = 'all' | 'butler' | string;

export type QuickItemKind = 'topic' | 'project' | 'page' | 'server' | 'all';

export interface SearchTerm {
  raw: string;
  text: string;
  /** 是否显式带 T 前缀（如 T328）；显式 T 号只匹配话题编号 */
  code: boolean;
  /** 可作为编号匹配的数值（T328 或纯数字 328） */
  number: number | null;
}

export interface IndexedTopic {
  topic: SnapshotTopic;
  key: string;
  number: number | null;
  projectKey: string | null;
  projectTitle: string;
  projectLower: string;
  nodeInfo: TopicNodeInfo;
  isPeer: boolean;
  /** 远端节点展示名（主节点为空字符串） */
  nodeLabel: string;
  titleLower: string;
  /** 话题自身小写串：title + gist.essence + gist.goal + workspace + latest + nodeLabel + nodeId */
  ownLower: string;
  /** ownLower + ' ' + projectLower */
  fullLower: string;
  updatedAt: number;
  pinnedAt: number;
  archived: boolean;
  tone: ToneKey;
  word: string;
  live: boolean;
  sortRank: number;
}

export interface IndexedProject {
  project: SnapshotProject;
  key: string;
  keyLower: string;
  titleLower: string;
  hayLower: string;
  expired: boolean;
  closed: boolean;
  halted: boolean;
  updatedAt: number;
}

export interface SnapshotSearchIndex {
  topics: readonly IndexedTopic[];
  byKey: ReadonlyMap<string, IndexedTopic>;
  /** 同一编号可能跨节点并存，按本地优先 + 最近活跃排好 */
  byNumber: ReadonlyMap<number, readonly IndexedTopic[]>;
  projectMap: ReadonlyMap<string, SnapshotProject>;
  projectIds: ReadonlySet<string>;
  projects: readonly IndexedProject[];
  hasButler: boolean;
  /** 未归档置顶话题（按 pinned_at 升序） */
  pinned: readonly IndexedTopic[];
  /** 未归档活跃话题（等你/停住了/可能卡住/在做/有结果，不含置顶） */
  live: readonly IndexedTopic[];
  /** 未归档最近话题 Top-K（不含置顶与活跃） */
  recentTop: readonly IndexedTopic[];
}

export interface QuickItem {
  id: string;
  kind: QuickItemKind;
  title: string;
  sub: string;
  meta: string;
  number: number | null;
  to: string;
  tone?: ToneKey;
  topicKey?: string;
  /** T246 远端节点展示名；主节点省略 */
  nodeLabel?: string;
  /** 专项头像名（kind === 'project' 或作用域为管家/专项） */
  avatar?: string;
  archived?: boolean;
  /** 区分专项主副线 */
  lane?: 'main' | 'side';
  /** 点击切换到弹窗内完整语义搜索面板 */
  openFullSearch?: boolean;
}

export interface QuickSection {
  key: string;
  label: string;
  hint?: string;
  items: QuickItem[];
}

export interface ScopeChipOption {
  scope: QuickScope;
  label: string;
  avatar?: string;
  closed?: boolean;
}

export interface ParsedAtScope {
  /** 输入 `@管家 xxx` 或 `@专项名 xxx`（已敲空格）时锁定作用域 */
  scope: QuickScope | null;
  /** 剥离 `@负责人 ` 前缀后的查询词 */
  rest: string;
  /** 正在输入 `@xxx`（尚未敲空格）时的前缀词 */
  prefix: string | null;
}

export interface QuickPageDef {
  title: string;
  to: string;
  words: string;
  sub: string;
}

export const QUICK_PAGES: readonly QuickPageDef[] = [
  { title: '看板', to: '/board', words: '看板 首页 board home', sub: '要你处理、在做、最近结果' },
  { title: '大厅', to: '/butler', words: '大厅 管家 butler hall', sub: '与管家及各负责人对话' },
  { title: '新话题', to: '/new', words: '新话题 新建 new topic launch', sub: '直接开启一个新话题' },
  { title: '专项', to: '/projects', words: '专项 项目 projects', sub: '全部专项进展与负责人' },
  { title: '搜索', to: '/search', words: '搜索 语义 全文 search semantic', sub: '全文与语义搜索历史对话和产物' },
  { title: '用量', to: '/usage', words: '用量 费用 token cost usage', sub: '本周消耗、模型分布与费用估算' },
  { title: '设置', to: '/settings', words: '设置 配置 主题 节点 settings', sub: '模型、外观主题、多节点与偏好' },
];

export const QUICK_LIMITS = {
  pinned: 6,
  live: 6,
  recent: 6,
  pages: 5,
  topics: 10,
  scopedTopics: 40,
  projects: 6,
  serverHits: 6,
} as const;

const LIVE_TONES: ReadonlySet<ToneKey> = new Set<ToneKey>(['waiting', 'stopped', 'stuck', 'running', 'result']);
const CLOSED_PROJECT_STATUSES: ReadonlySet<string> = new Set<string>(['做完', '收起', '已取消']);

interface OwnTextCache {
  titleLower: string;
  baseLower: string;
}

const ownTextCache = new WeakMap<SnapshotTopic, OwnTextCache>();

function getOwnText(t: SnapshotTopic): OwnTextCache {
  const cached: OwnTextCache | undefined = ownTextCache.get(t);
  if (cached) return cached;
  const titleLower: string = (t.title ?? '').toLowerCase();
  const parts: string[] = [titleLower];
  if (t.gist?.essence) parts.push(t.gist.essence.toLowerCase());
  if (t.gist?.goal) parts.push(t.gist.goal.toLowerCase());
  if (t.workspace) parts.push(t.workspace.toLowerCase());
  if (t.latest) parts.push(t.latest.toLowerCase());
  if (t.node) parts.push(t.node.toLowerCase());
  const next: OwnTextCache = { titleLower, baseLower: parts.join(' ') };
  ownTextCache.set(t, next);
  return next;
}

interface ProjectTextCache {
  keyLower: string;
  titleLower: string;
  hayLower: string;
  closed: boolean;
  expired: boolean;
  halted: boolean;
}

const projectTextCache = new WeakMap<SnapshotProject, ProjectTextCache>();

function getProjectText(p: SnapshotProject): ProjectTextCache {
  const cached: ProjectTextCache | undefined = projectTextCache.get(p);
  if (cached) return cached;
  const keyLower: string = p.key.toLowerCase();
  const titleLower: string = (p.title ?? '').toLowerCase();
  const goalLower: string = (p.goal ?? '').toLowerCase();
  const reasonLower: string = (p.status_reason ?? '').toLowerCase();
  const hayLower: string = [titleLower, goalLower, reasonLower, keyLower].filter(Boolean).join(' ');
  const expired = !!p.expired;
  const closed = expired || CLOSED_PROJECT_STATUSES.has(p.status);
  const halted = isHalted(p);
  const next: ProjectTextCache = { keyLower, titleLower, hayLower, closed, expired, halted };
  projectTextCache.set(p, next);
  return next;
}

/** 线性 Top-K 选择：避免空态对 1,000+ 话题做 O(N log N) 全量排序 */
export function pickTopRecent(
  items: readonly IndexedTopic[],
  k: number,
  skip?: ReadonlySet<string>,
  predicate?: (entry: IndexedTopic) => boolean,
): IndexedTopic[] {
  if (k <= 0) return [];
  const before = (a: IndexedTopic, b: IndexedTopic): boolean => (
    a.updatedAt !== b.updatedAt ? a.updatedAt > b.updatedAt : byNumberDesc(a.topic, b.topic) < 0
  );
  const top: IndexedTopic[] = [];
  for (const entry of items) {
    if (skip?.has(entry.key)) continue;
    if (predicate && !predicate(entry)) continue;
    if (top.length < k) {
      top.push(entry);
      for (let j = top.length - 1; j > 0 && before(top[j], top[j - 1]); j -= 1) {
        const tmp = top[j - 1];
        top[j - 1] = top[j];
        top[j] = tmp;
      }
    } else if (before(entry, top[k - 1])) {
      top[k - 1] = entry;
      for (let j = k - 1; j > 0 && before(top[j], top[j - 1]); j -= 1) {
        const tmp = top[j - 1];
        top[j - 1] = top[j];
        top[j] = tmp;
      }
    }
  }
  return top;
}

function peersSignature(peers: readonly PeerInfo[]): string {
  if (!peers.length) return '';
  return peers.map((p: PeerInfo) => `${p.url}=${p.label}`).join('|');
}

interface CachedIndex {
  topics: readonly SnapshotTopic[];
  projects: readonly SnapshotProject[];
  questions: readonly QuestionView[];
  peersSig: string;
  index: SnapshotSearchIndex;
}

let cachedSnapshotIndex: CachedIndex | null = null;

/** 为单测清理快照缓存 */
export function resetSearchIndexCache(): void {
  cachedSnapshotIndex = null;
}

/** 基于本地快照构建（或复用）内存检索索引 */
export function getSearchIndex(
  topics: readonly SnapshotTopic[],
  projects: readonly SnapshotProject[],
  questions: readonly QuestionView[] = [],
  peers: readonly PeerInfo[] = [],
): SnapshotSearchIndex {
  const peersSig: string = peersSignature(peers);
  if (
    cachedSnapshotIndex &&
    cachedSnapshotIndex.topics === topics &&
    cachedSnapshotIndex.projects === projects &&
    cachedSnapshotIndex.questions === questions &&
    cachedSnapshotIndex.peersSig === peersSig
  ) {
    return cachedSnapshotIndex.index;
  }

  const qKeys = new Set<string>();
  for (const q of questions) {
    if (q.topic_key) qKeys.add(q.topic_key);
  }

  const sortedProjects: SnapshotProject[] = projects.filter(ordinaryProject).sort(byProjectStart);
  const projectMap = new Map<string, SnapshotProject>();
  const projectIds = new Set<string>();
  const indexedProjects: IndexedProject[] = [];
  for (const p of sortedProjects) {
    projectMap.set(p.key, p);
    projectIds.add(p.key);
    const pt: ProjectTextCache = getProjectText(p);
    indexedProjects.push({
      project: p,
      key: p.key,
      keyLower: pt.keyLower,
      titleLower: pt.titleLower,
      hayLower: pt.hayLower,
      expired: pt.expired,
      closed: pt.closed,
      halted: pt.halted,
      updatedAt: p.updated_at || 0,
    });
  }

  let hasButler = false;
  const indexedTopics: IndexedTopic[] = [];
  const byKey = new Map<string, IndexedTopic>();
  const byNumberMutable = new Map<number, IndexedTopic[]>();
  const pinned: IndexedTopic[] = [];
  const live: IndexedTopic[] = [];

  for (const t of topics) {
    if (t.kind === 'butler') {
      hasButler = true;
      continue;
    }
    if (t.kind !== 'topic') continue;

    const own: OwnTextCache = getOwnText(t);
    const proj: SnapshotProject | undefined = t.project_key ? projectMap.get(t.project_key) : undefined;
    const projectTitle: string = proj?.title ?? '';
    const projectLower: string = proj ? getProjectText(proj).titleLower : '';
    const nodeInfo: TopicNodeInfo = topicNodeInfo(t, peers);
    const isPeer: boolean = nodeInfo.isPeer;
    const nodeLabel: string = isPeer ? nodeInfo.label : '';
    const nodeExtra: string = isPeer ? `${nodeLabel} ${nodeInfo.nodeId}`.toLowerCase() : '';
    const ownLower: string = nodeExtra ? `${own.baseLower} ${nodeExtra}` : own.baseLower;
    const fullLower: string = projectLower ? `${ownLower} ${projectLower}` : ownLower;

    const rawTone: ToneKey = listTone(t);
    const tone: ToneKey = qKeys.has(t.key) ? 'waiting' : rawTone;
    const word: string = toneWord(tone);
    const archived = !!t.archived;
    const pinnedAt: number = isPinned(t) ? (t.pinned_at as number) : 0;
    const isLiveTone: boolean = !archived && LIVE_TONES.has(tone);

    const entry: IndexedTopic = {
      topic: t,
      key: t.key,
      number: t.number,
      projectKey: t.project_key ?? null,
      projectTitle,
      projectLower,
      nodeInfo,
      isPeer,
      nodeLabel,
      titleLower: own.titleLower,
      ownLower,
      fullLower,
      updatedAt: t.updated_at || 0,
      pinnedAt,
      archived,
      tone,
      word,
      live: isLiveTone,
      sortRank: TONE_RANK[tone] ?? 7,
    };

    indexedTopics.push(entry);
    byKey.set(entry.key, entry);
    if (entry.number !== null) {
      const bucket = byNumberMutable.get(entry.number);
      if (bucket) bucket.push(entry);
      else byNumberMutable.set(entry.number, [entry]);
    }

    if (!archived && pinnedAt > 0) {
      pinned.push(entry);
    } else if (isLiveTone) {
      live.push(entry);
    }
  }

  for (const bucket of byNumberMutable.values()) {
    if (bucket.length > 1) {
      bucket.sort((a: IndexedTopic, b: IndexedTopic) => {
        if (a.isPeer !== b.isPeer) return a.isPeer ? 1 : -1;
        if (a.archived !== b.archived) return a.archived ? 1 : -1;
        return b.updatedAt - a.updatedAt || a.key.localeCompare(b.key);
      });
    }
  }

  pinned.sort((a: IndexedTopic, b: IndexedTopic) => a.pinnedAt - b.pinnedAt || a.key.localeCompare(b.key));
  live.sort((a: IndexedTopic, b: IndexedTopic) => (
    a.sortRank - b.sortRank ||
    b.updatedAt - a.updatedAt ||
    byNumberDesc(a.topic, b.topic)
  ));

  const skipRecent = new Set<string>();
  for (const p of pinned) skipRecent.add(p.key);
  for (const l of live) skipRecent.add(l.key);
  const recentTop: IndexedTopic[] = pickTopRecent(
    indexedTopics,
    QUICK_LIMITS.recent,
    skipRecent,
    (entry: IndexedTopic) => !entry.archived,
  );

  const index: SnapshotSearchIndex = {
    topics: indexedTopics,
    byKey,
    byNumber: byNumberMutable,
    projectMap,
    projectIds,
    projects: indexedProjects,
    hasButler,
    pinned,
    live,
    recentTop,
  };

  cachedSnapshotIndex = { topics, projects, questions, peersSig, index };
  return index;
}

/** 切分多词查询：支持 `T328`、`t 328`、纯数字与普通中英文关键词 */
export function parseSearchTerms(raw: string): SearchTerm[] {
  const trimmed: string = raw.trim();
  if (!trimmed) return [];
  const singleT = /^[tT]\s+(\d{1,6})$/u.exec(trimmed);
  if (singleT) {
    return [{ raw: trimmed, text: `t${singleT[1]}`, code: true, number: Number(singleT[1]) }];
  }
  const out: SearchTerm[] = [];
  for (const part of trimmed.split(/\s+/u)) {
    if (!part) continue;
    const tMatch = /^[tT](\d{1,6})$/u.exec(part);
    if (tMatch) {
      out.push({ raw: part, text: part.toLowerCase(), code: true, number: Number(tMatch[1]) });
      continue;
    }
    if (/^\d{1,6}$/u.test(part)) {
      out.push({ raw: part, text: part, code: false, number: Number(part) });
      continue;
    }
    out.push({ raw: part, text: part.toLowerCase(), code: false, number: null });
  }
  return out;
}

function matchScopeToken(
  token: string,
  projects: readonly IndexedProject[],
  hasButler: boolean,
): QuickScope | null {
  const tok: string = token.trim().toLowerCase();
  if (!tok) return null;
  if (hasButler && (tok === '管家' || tok === 'butler' || '管家'.startsWith(tok) || 'butler'.startsWith(tok))) {
    return 'butler';
  }
  const exact = projects.find((p: IndexedProject) => p.keyLower === tok || p.titleLower === tok);
  if (exact) return exact.key;
  const starts = projects.find((p: IndexedProject) => p.titleLower.startsWith(tok) || p.keyLower.startsWith(tok));
  if (starts) return starts.key;
  const contains = projects.find((p: IndexedProject) => p.titleLower.includes(tok));
  return contains ? contains.key : null;
}

/** 解析输入框开头的 `@负责人` 作用域语法 */
export function parseAtScope(
  raw: string,
  index: Pick<SnapshotSearchIndex, 'projects' | 'hasButler'>,
): ParsedAtScope {
  const trimmedStart: string = raw.trimStart();
  if (!trimmedStart.startsWith('@')) return { scope: null, rest: raw, prefix: null };
  const spaceMatch: RegExpExecArray | null = /^@(\S+)\s+([\s\S]*)$/u.exec(trimmedStart);
  if (spaceMatch) {
    const matched: QuickScope | null = matchScopeToken(spaceMatch[1], index.projects, index.hasButler);
    if (matched) return { scope: matched, rest: spaceMatch[2], prefix: null };
    return { scope: null, rest: raw, prefix: null };
  }
  return { scope: null, rest: '', prefix: trimmedStart.slice(1) };
}

/** 构造作用域芯片列表（输入 `@xx` 时自动按前缀过滤） */
export function buildScopeOptions(
  index: Pick<SnapshotSearchIndex, 'projects' | 'hasButler'>,
  prefix: string | null = null,
): ScopeChipOption[] {
  const all: ScopeChipOption[] = [{ scope: 'all', label: '全部负责人' }];
  if (index.hasButler) {
    all.push({ scope: 'butler', label: '管家', avatar: 'butler' });
  }
  for (const p of index.projects) {
    if (!prefix && p.closed) continue;
    all.push({
      scope: p.key,
      label: p.project.title,
      avatar: p.project.avatar,
      closed: p.closed,
    });
  }
  if (prefix === null) return all;
  const needle: string = prefix.trim().toLowerCase();
  if (!needle) return all.filter((o: ScopeChipOption) => o.scope !== 'all');
  return all.filter((o: ScopeChipOption) => {
    if (o.scope === 'all') return false;
    if (o.scope === 'butler') return '管家'.includes(needle) || 'butler'.includes(needle);
    return o.label.toLowerCase().includes(needle) || o.scope.toLowerCase().includes(needle);
  });
}

/** 判定话题是否归属指定负责人作用域 */
export function topicInScope(
  entry: IndexedTopic,
  scope: QuickScope,
  projectIds: ReadonlySet<string>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') {
    return !entry.projectKey || !projectIds.has(entry.projectKey);
  }
  return entry.projectKey === scope;
}

function termHitsTopic(term: SearchTerm, entry: IndexedTopic, hay: string): boolean {
  if (term.code) return entry.number === term.number;
  if (term.number !== null && entry.number === term.number) return true;
  return hay.includes(term.text);
}

/** 在预建索引中即时过滤话题（0ms） */
export function searchTopicsIndexed(
  index: SnapshotSearchIndex,
  terms: readonly SearchTerm[],
  scope: QuickScope = 'all',
  limit: number = QUICK_LIMITS.topics,
): IndexedTopic[] {
  if (!terms.length) return [];

  // 单个纯 T 号查询走 O(1) Map 直达（保留多节点同号话题）
  if (terms.length === 1 && terms[0].code && terms[0].number !== null) {
    const bucket = index.byNumber.get(terms[0].number) ?? [];
    return bucket
      .filter((e: IndexedTopic) => topicInScope(e, scope, index.projectIds))
      .slice(0, limit);
  }

  const scored: { entry: IndexedTopic; score: number }[] = [];
  for (const entry of index.topics) {
    if (!topicInScope(entry, scope, index.projectIds)) continue;
    let allMatched = true;
    let ownHit = false;
    let titleHit = false;
    let exactNum = false;

    for (const term of terms) {
      if (!termHitsTopic(term, entry, entry.fullLower)) {
        allMatched = false;
        break;
      }
      if (term.number !== null && entry.number === term.number) {
        exactNum = true;
        ownHit = true;
      }
      if (!term.code && entry.ownLower.includes(term.text)) {
        ownHit = true;
      }
      if (!term.code && entry.titleLower.includes(term.text)) {
        titleHit = true;
      }
    }
    if (!allMatched) continue;
    // 在 scope === 'all' 下，仅命中专项名而未命中话题自身字段的不展开刷屏（专项本身会列在专项组）
    if (scope === 'all' && !ownHit) continue;

    let score = 0;
    if (exactNum) score += 1000;
    if (titleHit) score += 300;
    if (!entry.archived) score += 80;
    if (entry.live) score += 40;
    if (entry.pinnedAt > 0) score += 20;
    if (!entry.isPeer) score += 5;
    scored.push({ entry, score });
  }

  scored.sort((a, b) => (
    b.score - a.score ||
    a.entry.sortRank - b.entry.sortRank ||
    b.entry.updatedAt - a.entry.updatedAt ||
    byNumberDesc(a.entry.topic, b.entry.topic)
  ));
  return scored.slice(0, limit).map((x) => x.entry);
}

/** 在预建索引中即时过滤专项 */
export function searchProjectsIndexed(
  index: SnapshotSearchIndex,
  terms: readonly SearchTerm[],
  limit: number = QUICK_LIMITS.projects,
): IndexedProject[] {
  if (!terms.length || terms.some((t: SearchTerm) => t.code)) return [];
  const hits: { entry: IndexedProject; score: number }[] = [];
  for (const p of index.projects) {
    if (!terms.every((t: SearchTerm) => p.hayLower.includes(t.text))) continue;
    let score = 0;
    if (terms.some((t: SearchTerm) => p.titleLower.startsWith(t.text))) score += 200;
    else if (terms.some((t: SearchTerm) => p.titleLower.includes(t.text))) score += 100;
    if (!p.closed) score += 50;
    if (p.halted) score += 15;
    hits.push({ entry: p, score });
  }
  hits.sort((a, b) => b.score - a.score || b.entry.updatedAt - a.entry.updatedAt);
  return hits.slice(0, limit).map((x) => x.entry);
}

/** 即时过滤常用页面 */
export function searchPages(terms: readonly SearchTerm[], limit: number = QUICK_LIMITS.pages): QuickPageDef[] {
  if (!terms.length) return QUICK_PAGES.slice(0, limit);
  if (terms.some((t: SearchTerm) => t.code)) return [];
  return QUICK_PAGES.filter((p: QuickPageDef) => {
    const hay: string = `${p.title} ${p.words} ${p.sub}`.toLowerCase();
    return terms.every((t: SearchTerm) => hay.includes(t.text));
  }).slice(0, limit);
}

function topicToQuickItem(entry: IndexedTopic, hasButler: boolean): QuickItem {
  const parts: string[] = [];
  if (entry.projectTitle) {
    parts.push(entry.projectTitle);
  } else if (entry.isPeer) {
    const ws = entry.topic.workspace ?? '';
    if (ws && ws !== entry.nodeLabel) parts.push(ws);
  } else if (hasButler) {
    parts.push('管家');
  }
  if (entry.archived) parts.push('已归档');

  return {
    id: `t:${entry.key}`,
    kind: 'topic',
    title: entry.topic.title,
    sub: parts.join(' · '),
    meta: entry.word,
    number: entry.number,
    to: `/topics/${encodeURIComponent(entry.key)}`,
    tone: entry.tone,
    topicKey: entry.key,
    ...(entry.isPeer ? { nodeLabel: entry.nodeLabel } : {}),
    ...(entry.archived ? { archived: true } : {}),
  };
}

function projectToQuickItem(entry: IndexedProject): QuickItem {
  const p: SnapshotProject = entry.project;
  const sub: string = (p.goal || p.status_reason || '').replace(/^\s*目标\s*[:：]\s*/u, '');
  const metaParts: string[] = [];
  if (entry.expired) metaParts.push('已过期');
  else if (entry.halted) metaParts.push('停住了');
  else if (p.status) metaParts.push(p.status);
  if (p.counts?.topics) metaParts.push(`${p.counts.topics} 个话题`);

  return {
    id: `p:${p.key}`,
    kind: 'project',
    title: p.title,
    sub: sub || '专项负责人与成员话题',
    meta: metaParts.join(' · '),
    number: null,
    to: `/projects/${encodeURIComponent(p.key)}`,
    avatar: p.avatar,
    lane: p.lane === 'main' ? 'main' : 'side',
  };
}

function pageToQuickItem(p: QuickPageDef): QuickItem {
  return {
    id: `page:${p.to}`,
    kind: 'page',
    title: p.title,
    sub: p.sub,
    meta: '页面',
    number: null,
    to: p.to,
  };
}

function serverHitPath(h: SearchHit): string {
  const base: string = h.kind === 'butler' ? '/butler' : `/topics/${encodeURIComponent(h.topic_key)}`;
  return h.seq === null ? base : `${base}?seq=${h.seq}`;
}

export interface BuildQuickSectionsInput {
  index: SnapshotSearchIndex;
  query: string;
  scope: QuickScope;
  serverHits?: readonly SearchHit[];
}

/** 构造 ⌘K 命令面板的分组列表（空态 0ms 切片，输入态即时过滤 + 可选服务端正文补齐） */
export function buildQuickSections({
  index,
  query,
  scope,
  serverHits = [],
}: BuildQuickSectionsInput): QuickSection[] {
  const cleanQ: string = query.trim();
  const terms: SearchTerm[] = parseSearchTerms(cleanQ);
  const sections: QuickSection[] = [];

  // 1) 空态（未输入关键词）
  if (!terms.length) {
    if (scope !== 'all') {
      if (scope === 'butler') {
        sections.push({
          key: 'scope-entry',
          label: '当前范围',
          items: [{
            id: 'scope:butler',
            kind: 'page',
            title: '进入大厅（管家对话）',
            sub: '查看管家时间线与直管话题',
            meta: '大厅',
            number: null,
            to: '/butler',
            avatar: 'butler',
          }],
        });
      } else {
        const proj = index.projects.find((p: IndexedProject) => p.key === scope);
        if (proj) {
          sections.push({
            key: 'scope-entry',
            label: '当前专项',
            items: [projectToQuickItem(proj)],
          });
        }
      }

      const scoped: IndexedTopic[] = index.topics
        .filter((e: IndexedTopic) => !e.archived && topicInScope(e, scope, index.projectIds))
        .sort((a: IndexedTopic, b: IndexedTopic) => {
          if (a.live !== b.live) return a.live ? -1 : 1;
          if (a.live && b.live && a.sortRank !== b.sortRank) return a.sortRank - b.sortRank;
          return b.updatedAt - a.updatedAt || byNumberDesc(a.topic, b.topic);
        })
        .slice(0, QUICK_LIMITS.scopedTopics);

      if (scoped.length) {
        sections.push({
          key: 'scoped-topics',
          label: scope === 'butler' ? '管家名下话题' : '专项内话题',
          items: scoped.map((e: IndexedTopic) => topicToQuickItem(e, index.hasButler)),
        });
      }
      return sections;
    }

    if (index.pinned.length) {
      sections.push({
        key: 'pinned',
        label: '置顶',
        items: index.pinned.slice(0, QUICK_LIMITS.pinned).map((e: IndexedTopic) => topicToQuickItem(e, index.hasButler)),
      });
    }
    if (index.live.length) {
      sections.push({
        key: 'live',
        label: '等你和在做',
        items: index.live.slice(0, QUICK_LIMITS.live).map((e: IndexedTopic) => topicToQuickItem(e, index.hasButler)),
      });
    }
    if (index.recentTop.length) {
      sections.push({
        key: 'recent',
        label: '最近',
        items: index.recentTop.slice(0, QUICK_LIMITS.recent).map((e: IndexedTopic) => topicToQuickItem(e, index.hasButler)),
      });
    }
    sections.push({
      key: 'pages',
      label: '页面',
      items: QUICK_PAGES.slice(0, QUICK_LIMITS.pages).map(pageToQuickItem),
    });
    return sections;
  }

  // 2) 搜索态（即时本地过滤）
  const topicLimit: number = scope === 'all' ? QUICK_LIMITS.topics : QUICK_LIMITS.scopedTopics;
  const matchedTopics: IndexedTopic[] = searchTopicsIndexed(index, terms, scope, topicLimit);
  if (matchedTopics.length) {
    sections.push({
      key: 'topics',
      label: '话题',
      hint: matchedTopics.some((t: IndexedTopic) => t.archived) ? '含已归档' : undefined,
      items: matchedTopics.map((e: IndexedTopic) => topicToQuickItem(e, index.hasButler)),
    });
  }

  if (scope === 'all') {
    const matchedProjects: IndexedProject[] = searchProjectsIndexed(index, terms, QUICK_LIMITS.projects);
    if (matchedProjects.length) {
      sections.push({
        key: 'projects',
        label: '专项',
        items: matchedProjects.map(projectToQuickItem),
      });
    }

    const matchedPages: QuickPageDef[] = searchPages(terms, QUICK_LIMITS.pages);
    if (matchedPages.length) {
      sections.push({
        key: 'pages',
        label: '页面',
        items: matchedPages.map(pageToQuickItem),
      });
    }
  }

  // 3) 后端字面正文/产物补充命中（防抖返回后静默叠加，不阻塞本地 0ms）
  const localKeys = new Set<string>(matchedTopics.map((t: IndexedTopic) => t.key));
  const extraServer: QuickItem[] = [];
  for (const h of serverHits) {
    if (extraServer.length >= QUICK_LIMITS.serverHits) break;
    // 只补充对话正文、产物，或本地快照尚未命中的远端/历史话题
    if (h.seq === null && h.source !== 'artifact' && localKeys.has(h.topic_key)) continue;
    const localEntry: IndexedTopic | undefined = index.byKey.get(h.topic_key);
    if (localEntry && !topicInScope(localEntry, scope, index.projectIds)) continue;
    const snippet: string = (h.artifact_name || h.snippet || '').replace(/[*`#>]+/gu, '').trim();
    extraServer.push({
      id: `srv:${h.topic_key}:${h.seq ?? 't'}:${extraServer.length}`,
      kind: 'server',
      title: h.title || localEntry?.topic.title || h.topic_key,
      sub: h.source === 'artifact' ? `产物 · ${snippet}` : snippet,
      meta: h.source === 'artifact' ? '产物' : h.seq !== null ? '对话正文' : '后端匹配',
      number: h.number ?? localEntry?.number ?? null,
      to: serverHitPath(h),
      tone: localEntry?.tone,
      topicKey: h.topic_key,
      ...(localEntry?.isPeer ? { nodeLabel: localEntry.nodeLabel } : {}),
    });
  }
  if (extraServer.length) {
    sections.push({
      key: 'server',
      label: '对话与产物',
      hint: '服务端补齐',
      items: extraServer,
    });
  }

  // 4) 始终保留切换至现有后端语义搜索 / 搜索页的入口
  sections.push({
    key: 'all',
    label: '',
    items: [{
      id: 'all:search',
      kind: 'all',
      title: `全文 / 语义搜索“${cleanQ}”`,
      sub: '在完整搜索面板中继续查找（支持语义检索）',
      meta: '语义搜索',
      number: null,
      to: `/search?q=${encodeURIComponent(cleanQ)}`,
      openFullSearch: true,
    }],
  });

  return sections;
}

export const flatQuickItems = (sections: readonly QuickSection[]): QuickItem[] =>
  sections.flatMap((s: QuickSection) => s.items);

export function moveQuickIndex(current: number, delta: number, total: number): number {
  if (total <= 0) return 0;
  return (((current + delta) % total) + total) % total;
}

export interface StandaloneWindowLike {
  matchMedia?: (q: string) => { matches: boolean };
  navigator?: { standalone?: boolean; userAgent?: string };
  document?: { documentElement?: { classList?: { contains: (c: string) => boolean } } };
}

/** 判定当前是否处于 PWA 独立窗口模式（Chrome/Safari 添加到桌面应用） */
export function isStandalonePwa(
  win: StandaloneWindowLike | undefined = typeof window !== 'undefined' ? (window as unknown as StandaloneWindowLike) : undefined,
): boolean {
  if (!win) return false;
  try {
    if (win.matchMedia?.('(display-mode: standalone)').matches) return true;
  } catch {
    /* ignore */
  }
  if (win.navigator?.standalone === true) return true;
  if (win.document?.documentElement?.classList?.contains('covey-standalone')) return true;
  return false;
}

export interface DigitShortcutInput {
  dialogOpen: boolean;
  standalone: boolean;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  key: string;
  code?: string;
  isComposing?: boolean;
}

/**
 * ⌘1–9 快捷键安全门禁（UI-A4 护栏）：
 * - 仅在命令面板打开（dialogOpen === true）或 PWA 独立窗口（standalone === true）下才允许拦截；
 * - 面板关闭且在普通 Chrome 浏览器标签页内时严格返回 null，绝不抢占浏览器切标签快捷键；
 * - 返回 1–9 表示应拦截并跳转对应序号（1-based），返回 null 表示放行。
 */
export function shouldInterceptDigitShortcut(input: DigitShortcutInput): number | null {
  if (!input.dialogOpen && !input.standalone) return null;
  if (input.isComposing) return null;
  if (!(input.metaKey || input.ctrlKey)) return null;
  if (input.altKey || input.shiftKey) return null;

  let digit: number | null = null;
  if (/^[1-9]$/u.test(input.key)) {
    digit = Number(input.key);
  } else if (input.code && /^Digit([1-9])$/u.test(input.code)) {
    digit = Number(input.code.slice(5));
  }
  return digit;
}

/** 检测是否为 macOS（决定键帽显示 ⌘ 还是 Ctrl+） */
export function isMacPlatform(
  nav: { platform?: string; userAgent?: string } | undefined = typeof navigator !== 'undefined' ? navigator : undefined,
): boolean {
  if (!nav) return true;
  const raw: string = `${nav.platform ?? ''} ${nav.userAgent ?? ''}`;
  return /mac|iphone|ipad|ipod/iu.test(raw);
}
