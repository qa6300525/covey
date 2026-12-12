/* ⌘K 快速切换（数据约定 v68）：本地秒出的部分（话题、专项、页面、记忆标题）和服务端补的部分（对话正文、超过 30 天的话题）
 * 怎么筛、怎么排、点了去哪，以及 @负责人 / 作用域范围过滤。纯函数，组件在 QuickSwitch.tsx，单测在 scripts/quick-switch.test.mjs。
 * 说法和服务端一样（shared/search.ts）：几个词都要中；T514 只认号；纯数字号和字面都认；只中专项名的话题不一个个列（专项本身列出来）。 */
import type {
  PluginWorkbenchIcon, SearchArchiveHit, SearchGroup, SearchResult, SnapshotProject, SnapshotTopic, TopicKind,
} from '@shared/api.interface';
import { searchTerms, termsHitTopic, type SearchTerm } from '@shared/search';
import { byNumberDesc, type ToneKey } from './lib';
import {
  getSearchIndex,
  indexedTopicInScope,
  searchProjectsIndexed,
  searchTopicsIndexed,
  type IndexedProject,
  type IndexedTopic,
  type SnapshotSearchIndex,
} from './searchIndex';
import { isLeadTopic, selectProjectStatus, selectTopicView } from './topicSelectors';
import { matchWorkbenchApps, type WorkbenchAppItem } from './workbenchApps';

export type QuickKind = 'topic' | 'project' | 'app' | 'page' | 'memory' | 'turn' | 'archive' | 'all';
/** 检索作用域：all 全部负责人，butler 管家名下独立话题，其余为专项 key */
export type QuickScope = 'all' | 'butler' | string;

export interface QuickItem {
  id: string;
  kind: QuickKind;
  title: string;
  /** 第二行：专项名、命中的一段、页面说明 */
  sub: string;
  /** 右边小字：状态、几处、多久以前 */
  meta: string;
  number: number | null;
  to: string;
  tone?: ToneKey;
  /** 超过 30 天、网页上没有的话题：打开时先发 topic_fetch 取回 */
  fetch?: boolean;
  /** 工作台应用图标（仅 kind='app'） */
  icon?: PluginWorkbenchIcon;
  /** 安全外链地址（仅 external_link 应用） */
  externalUrl?: string | null;
}
export interface QuickSection {
  key: string;
  label: string;
  /** 分组头右侧轻量提示（如「穿透折叠与归档」） */
  hint?: string;
  items: QuickItem[];
}
export interface VisibleQuickSection extends QuickSection {
  /** 该分组总条数（未截断前） */
  totalCount: number;
  /** 超长分组渐进渲染下尚未露出的剩余条数 */
  hiddenCount: number;
}
export interface VisibleSectionsSlice {
  sections: VisibleQuickSection[];
  hasMore: boolean;
  totalHidden: number;
}

export interface ParsedAtScope {
  /** 已确定的作用域（输入 `@管家 词` 或 `@专项名 词` 时命中），否则为 null */
  scope: QuickScope | null;
  /** 去掉 `@负责人 ` 前缀后的纯检索词 */
  rest: string;
  /** 正在输入 `@xxx`（尚未敲空格）时的前缀词，用来过滤作用域胶囊 */
  prefix: string | null;
}

/** 每组最多几条：全局 scope='all' 保持紧凑上限；限定单个专项/管家范围时放开完整翻阅 */
export const QUICK_MOST = { topics: 8, projects: 8, apps: 6, pages: 4, memory: 4, turns: 6, archive: 4, pinned: 6, live: 6, recent: 5 } as const;
/** 单组超过此条数时启用分批渐进渲染，避免超大专项首屏卡顿 */
export const QUICK_SCOPED_RENDER_THRESHOLD = 60;
/** 超大专项首屏及每次滚底/点行追加渲染条数 */
export const QUICK_SCOPED_RENDER_BATCH = 40;

/** 一个会话的地址：管家在大厅，负责人在专项页的「对话」，其余是话题页；seq 定位到那一轮 */
export function convPath(kind: TopicKind, key: string, projectKey: string | null, seq: number | null = null): string {
  const at: string = seq !== null ? `?seq=${seq}` : '';
  if (kind === 'butler') return `/butler${at}`;
  if (kind === 'lead' && projectKey) return `/projects/${encodeURIComponent(projectKey)}/chat${at}`;
  return `/topics/${encodeURIComponent(key)}${at}`;
}

/** 历史话题的地址：话题页带 fetch=1，进去先取回 */
export const archivePath = (key: string): string => `/topics/${encodeURIComponent(key)}?fetch=1`;

/** 常用页面：名字和能搜到它的词（中英文都认） */
export const PAGES: ReadonlyArray<{ title: string; to: string; words: string; sub: string }> = [
  { title: '看板', to: '/', words: '看板 首页 board home', sub: '要你处理、在做、最近交付' },
  { title: '全部动态', to: '/activity', words: '全部动态 动态 时间线 activity feed', sub: '管家、负责人与话题全员时间线' },
  { title: '管家', to: '/butler', words: '管家 大厅 butler hall', sub: '与管家一对一对话及直管独立话题' },
  { title: '新话题', to: '/new', words: '新话题 新建 new topic launch', sub: '直接开新话题，可选归属专项' },
  { title: '所有话题', to: '/topics', words: '话题 列表 topics', sub: '按状态筛' },
  { title: '全部专项', to: '/projects', words: '专项 历史专项 专项一览 projects history', sub: '活跃与历史专项' },
  { title: '周期任务', to: '/schedules', words: '周期任务 定时 schedule', sub: '到点起一轮' },
  { title: '设置', to: '/settings', words: '设置 配置 模型 settings config model', sub: '模型、代答、更新' },
  { title: '记忆', to: '/settings/memory', words: '记忆 规矩 资料 memory', sub: '规矩与资料' },
  { title: '工作空间', to: '/settings/workspace', words: '工作空间 主目录 常用路径 设备 仓库 workspace repo', sub: '主目录、常用路径、设备' },
  { title: '用量', to: '/settings/usage', words: '用量 token usage 花费', sub: '每天的 token' },
];
const INDEXED_PAGES: ReadonlyArray<{ page: typeof PAGES[number]; hayLower: string }> = PAGES.map((p) => ({
  page: p,
  hayLower: `${p.title} ${p.words}`.toLowerCase(),
}));

/** 按词匹配负责人（管家或某个专项），供 `@管家 词` / `@专项 词` 解析复用 */
export function matchScopeToken(
  token: string,
  projects: readonly SnapshotProject[],
  hasButler: boolean,
  indexedProjects?: readonly IndexedProject[],
): QuickScope | null {
  const tok: string = token.trim().toLowerCase();
  if (!tok) return null;
  if (hasButler && (tok === '管家' || tok === 'butler' || '管家'.startsWith(tok) || 'butler'.startsWith(tok))) {
    return 'butler';
  }
  if (indexedProjects) {
    const exact = indexedProjects.find((p: IndexedProject) => p.keyLower === tok || p.titleLower === tok);
    if (exact) return exact.key;
    const starts = indexedProjects.find((p: IndexedProject) => p.titleLower.startsWith(tok));
    if (starts) return starts.key;
    const contains = indexedProjects.find((p: IndexedProject) => p.titleLower.includes(tok));
    return contains ? contains.key : null;
  }
  const exact: SnapshotProject | undefined = projects.find(
    (p: SnapshotProject) => p.key.toLowerCase() === tok || p.title.toLowerCase() === tok,
  );
  if (exact) return exact.key;
  const starts: SnapshotProject | undefined = projects.find((p: SnapshotProject) => p.title.toLowerCase().startsWith(tok));
  if (starts) return starts.key;
  const contains: SnapshotProject | undefined = projects.find((p: SnapshotProject) => p.title.toLowerCase().includes(tok));
  return contains ? contains.key : null;
}

/** 解析输入框开头的 `@负责人` 语法：`@管家 环境变量` 抽出 scope='butler'、rest='环境变量'；只输入 `@管` 时返回 prefix='管' 供胶囊筛选 */
export function parseAtScope(
  raw: string,
  projects: readonly SnapshotProject[],
  hasButler: boolean,
  indexedProjects?: readonly IndexedProject[],
): ParsedAtScope {
  const trimmedStart: string = raw.trimStart();
  if (!trimmedStart.startsWith('@')) return { scope: null, rest: raw, prefix: null };
  const spaceMatch: RegExpExecArray | null = /^@(\S+)\s+([\s\S]*)$/u.exec(trimmedStart);
  if (spaceMatch) {
    const matched: QuickScope | null = matchScopeToken(spaceMatch[1], projects, hasButler, indexedProjects);
    if (matched) return { scope: matched, rest: spaceMatch[2], prefix: null };
    return { scope: null, rest: raw, prefix: null };
  }
  const partial: string = trimmedStart.slice(1);
  return { scope: null, rest: '', prefix: partial };
}

/** 专项名（负责人对话的标题写专项名） */
const projectTitle = (projects: ReadonlyMap<string, SnapshotProject>, key: string | null | undefined): string => (key ? projects.get(key)?.title ?? '' : '');

/** 话题自己的字段（号以外）：标题、要点、群名，小写 */
const ownHay = (t: SnapshotTopic): string =>
  `${t.title} ${t.gist?.essence ?? ''} ${t.gist?.goal ?? ''} ${t.chat?.name ?? ''}`.toLowerCase();

/** 话题算不算中：每个词都中号、标题、要点、群名或专项名，且至少一个词中在话题自己身上（同服务端） */
export function topicHit(t: SnapshotTopic, terms: readonly SearchTerm[], project: string): boolean {
  const own: string = ownHay(t);
  if (!termsHitTopic(terms, t.number, `${own} ${project.toLowerCase()}`)) return false;
  return terms.some((x: SearchTerm) => (x.number !== null && x.number === t.number) || (!x.code && own.includes(x.text)));
}

const indexedTopicItem = (entry: IndexedTopic, hasButler: boolean): QuickItem => {
  const t: SnapshotTopic = entry.topic;
  const sub: string = entry.projectTitle || t.chat?.name || (hasButler ? '管家' : '');
  return {
    id: `t:${t.key}`, kind: 'topic', title: t.title, sub,
    meta: entry.word, number: t.number, to: convPath('topic', t.key, t.project_key), tone: entry.tone,
  };
};

/** 判定话题是否落在所选负责人作用域内 */
export function topicInScope(
  t: SnapshotTopic,
  scope: QuickScope,
  projectIds: ReadonlySet<string>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') return (!t.project_key || !projectIds.has(t.project_key)) && !t.chat;
  return t.project_key === scope;
}

/** 判定服务端会话命中是否落在所选负责人作用域内（管家范围排除群聊会话） */
function turnInScope(
  g: SearchGroup,
  scope: QuickScope,
  projectIds: ReadonlySet<string>,
  chatKeys: ReadonlySet<string>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') {
    return g.kind === 'butler'
      || (g.kind === 'topic' && !chatKeys.has(g.topic_key) && (!g.project_key || !projectIds.has(g.project_key)));
  }
  return g.project_key === scope;
}

/** 判定 30 天前归档话题是否落在所选负责人作用域内 */
function archiveInScope(
  r: SearchArchiveHit,
  scope: QuickScope,
  targetProject: SnapshotProject | undefined,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') return !r.project;
  return Boolean(targetProject && r.project === targetProject.title);
}

/** 本地话题：只列普通话题（管家是大厅，负责人随专项），复用预建小写索引；号对上的最前，再按标题、统一状态优先级、置顶、最近 */
export function matchTopics(
  topics: readonly SnapshotTopic[],
  projects: Map<string, SnapshotProject>,
  terms: readonly SearchTerm[],
  n: number = QUICK_MOST.topics,
): SnapshotTopic[] {
  if (!terms.length) return [];
  const projectList: SnapshotProject[] = [...projects.values()];
  const index: SnapshotSearchIndex = getSearchIndex(topics, projectList);
  const hits: IndexedTopic[] = searchTopicsIndexed(index, terms, n);
  return hits.map((entry: IndexedTopic) => entry.topic);
}

/** 本地专项：名字、目标里每个词都中（T 号不找专项） */
export function matchProjects(projects: readonly SnapshotProject[], terms: readonly SearchTerm[], n: number = QUICK_MOST.projects): SnapshotProject[] {
  if (!terms.length || terms.some((x: SearchTerm) => x.code)) return [];
  const index: SnapshotSearchIndex = getSearchIndex([], projects);
  return searchProjectsIndexed(index, terms, n);
}

/** 常用页面：名字或别名里每个词都中；hasButler 为假（管家关着）时没有大厅 */
export function matchPages(terms: readonly SearchTerm[], hasButler: boolean): typeof PAGES[number][] {
  const out: typeof PAGES[number][] = [];
  for (let i = 0; i < INDEXED_PAGES.length && out.length < QUICK_MOST.pages; i += 1) {
    const item = INDEXED_PAGES[i];
    if (!hasButler && item.page.to === '/butler') continue;
    if (!terms.length || terms.every((x: SearchTerm) => item.hayLower.includes(x.text))) out.push(item.page);
  }
  return out;
}

/** 多久以前（历史话题用，粗到天） */
export function daysAgo(at: number, now: number): string {
  const d: number = Math.floor((now - at) / 86400);
  return d >= 1 ? `${d} 天前` : '今天';
}

export interface QuickInput {
  q: string;
  /** 可选负责人范围（'all' | 'butler' | projectKey），也可通过输入 `@管家 词` 自动解析 */
  scope?: QuickScope;
  topics: readonly SnapshotTopic[];
  projects: readonly SnapshotProject[];
  hasButler: boolean;
  /** 记忆标题表筛出来的（已预建小写索引），已经带好地址 */
  memory: ReadonlyArray<{ code: string; title: string; to: string; kind: string }>;
  /** 服务端的结果（还没到是 null） */
  server: SearchResult | null;
  now: number;
  /** 可选：外部已准备好的预建搜索索引（QuickSwitch.tsx 传入，零重复构索引） */
  index?: SnapshotSearchIndex;
  /** 可选：当前 open 问题所属话题集合，确保空态与搜索状态与看板/侧栏一致 */
  qKeys?: ReadonlySet<string>;
  /** 可选：已启用工作台应用条目（穿透侧栏「更多应用」折叠） */
  apps?: readonly WorkbenchAppItem[];
}

function appToQuickItem(a: WorkbenchAppItem): QuickItem {
  const tone: ToneKey | undefined = a.badge?.tone === 'fail'
    ? 'stopped'
    : a.badge?.tone === 'wait' || a.attention
      ? 'waiting'
      : undefined;
  return {
    id: `app:${a.key}`,
    kind: 'app',
    title: a.title,
    sub: a.description || a.pluginName,
    meta: a.badge?.text || (a.template === 'external_link' ? '新标签' : '应用'),
    number: null,
    to: a.route,
    icon: a.icon,
    externalUrl: a.template === 'external_link' ? a.externalUrl : null,
    ...(tone ? { tone } : {}),
  };
}

/** 一屏的分组：有字时 话题 → 专项 → 页面 → 记忆 → 对话里提到 → 更早的话题 → 全部结果（T 号只在历史里时历史排最前）；
 *  没字时 置顶 → 等你和在做 → 最近 → 页面；限定负责人作用域时只返回该组内会话与穿透历史 */
export function quickSections(input: QuickInput): QuickSection[] {
  const index: SnapshotSearchIndex = input.index ?? getSearchIndex(input.topics, input.projects, input.qKeys, input.now);
  const { projectMap: projects, projectIds } = index;
  const explicitScope: QuickScope = input.scope && input.scope !== 'all' ? input.scope : 'all';
  const parsed: ParsedAtScope = explicitScope === 'all'
    ? parseAtScope(input.q, input.projects, input.hasButler, index.projects)
    : { scope: null, rest: input.q, prefix: null };
  const scope: QuickScope = explicitScope !== 'all' ? explicitScope : (parsed.scope ?? 'all');
  const queryText: string = explicitScope !== 'all' ? input.q : parsed.rest;
  const scoped: boolean = scope !== 'all';
  const targetProject: SnapshotProject | undefined = scoped && scope !== 'butler' ? projects.get(scope) : undefined;

  const terms: SearchTerm[] = searchTerms(queryText);
  const pages: QuickSection = {
    key: 'pages', label: '页面',
    items: scoped
      ? []
      : matchPages(terms, input.hasButler).map((p) => ({ id: `p:${p.to}`, kind: 'page' as const, title: p.title, sub: p.sub, meta: '', number: null, to: p.to })),
  };

  if (!terms.length) {
    let pinned: IndexedTopic[];
    let live: IndexedTopic[];
    let recent: IndexedTopic[];
    if (!scoped) {
      pinned = index.pinned.slice(0, QUICK_MOST.pinned);
      live = index.live.slice(0, QUICK_MOST.live);
      recent = index.recentTop.slice(0, QUICK_MOST.recent);
    } else {
      pinned = index.pinned.filter((e: IndexedTopic) => indexedTopicInScope(e, scope, projectIds));
      const taken = new Set<string>(pinned.map((e: IndexedTopic) => e.key));
      live = index.live.filter((e: IndexedTopic) => !taken.has(e.key) && indexedTopicInScope(e, scope, projectIds));
      for (const e of live) taken.add(e.key);
      recent = index.topics
        .filter((e: IndexedTopic) => !taken.has(e.key) && indexedTopicInScope(e, scope, projectIds))
        .sort((a: IndexedTopic, b: IndexedTopic) => (b.activityAt - a.activityAt) || byNumberDesc(a.topic, b.topic));
    }
    const labelWithCount = (base: string, n: number): string => (scoped ? `${base} · ${n}` : base);
    const appsSection: QuickSection = {
      key: 'apps',
      label: '应用',
      hint: '含已折叠应用',
      items: scoped ? [] : (input.apps ?? []).slice(0, QUICK_MOST.apps).map(appToQuickItem),
    };
    return [
      { key: 'pinned', label: labelWithCount('置顶', pinned.length), items: pinned.map((e: IndexedTopic) => indexedTopicItem(e, input.hasButler)) },
      { key: 'live', label: labelWithCount('等你和在做', live.length), items: live.map((e: IndexedTopic) => indexedTopicItem(e, input.hasButler)) },
      { key: 'recent', label: labelWithCount('最近', recent.length), items: recent.map((e: IndexedTopic) => indexedTopicItem(e, input.hasButler)) },
      appsSection,
      pages,
    ].filter((s: QuickSection) => s.items.length);
  }

  const localLimit: number = scoped ? index.topics.length : QUICK_MOST.topics;
  const local: IndexedTopic[] = searchTopicsIndexed(index, terms, localLimit, scope);
  const seen = new Set<string>(local.map((e: IndexedTopic) => e.key));
  const topics: QuickSection = {
    key: 'topics',
    label: scoped ? `话题 · ${local.length}` : '话题',
    hint: local.length ? '含已折叠更早话题' : undefined,
    items: local.map((e: IndexedTopic) => indexedTopicItem(e, input.hasButler)),
  };
  const projectHits: QuickSection = {
    key: 'projects', label: '专项',
    items: scoped
      ? []
      : searchProjectsIndexed(index, terms, QUICK_MOST.projects).map((p: SnapshotProject) => {
          const st = selectProjectStatus(p);
          const statusMeta: string = st.closed || st.ownerStopped || st.halted ? st.haltText : '';
          const topicMeta: string = p.counts?.topics ? `${p.counts.topics} 个话题` : '';
          return {
            id: `j:${p.key}`,
            kind: 'project' as const,
            title: p.title,
            sub: p.goal,
            meta: [statusMeta, topicMeta].filter(Boolean).join(' · '),
            number: null,
            to: `/projects/${encodeURIComponent(p.key)}`,
          };
        }),
  };
  const appHits: QuickSection = {
    key: 'apps',
    label: '应用',
    hint: '穿透侧栏折叠',
    items: scoped || !input.apps?.length
      ? []
      : matchWorkbenchApps(input.apps, terms).slice(0, QUICK_MOST.apps).map(appToQuickItem),
  };
  const memory: QuickSection = {
    key: 'memory', label: '记忆',
    items: scoped
      ? []
      : input.memory.slice(0, QUICK_MOST.memory).map((m) => ({ id: `m:${m.code}`, kind: 'memory' as const, title: m.title, sub: '', meta: m.kind, number: null, to: m.to })),
  };
  const server: SearchResult | null = input.server;
  const turns: QuickSection = {
    key: 'turns', label: '对话里提到',
    hint: '穿透正文',
    items: (server?.groups ?? [])
      .filter((g: SearchGroup) => g.hits.length && !seen.has(g.topic_key) && turnInScope(g, scope, projectIds, index.chatKeys))
      .slice(0, QUICK_MOST.turns)
      .map((g: SearchGroup) => {
        const hitTopic: SnapshotTopic | undefined = index.allTopicsByKey.get(g.topic_key);
        const view = hitTopic ? selectTopicView(hitTopic, { qKeys: input.qKeys, now: input.now }) : null;
        return {
          id: `g:${g.topic_key}`, kind: 'turn' as const,
          title: isLeadTopic(g) ? `${projectTitle(projects, g.project_key) || '专项'} · 负责人` : g.kind === 'butler' ? '管家' : g.title,
          sub: g.hits[0].snippet, meta: g.count > 1 ? `${g.count} 处` : '', number: g.kind === 'topic' ? g.number : null,
          to: convPath(g.kind, g.topic_key, g.project_key, g.hits[0].seq),
          ...(view ? { tone: view.tone } : {}),
        };
      }),
  };
  const archive: QuickSection = {
    key: 'archive', label: '更早的话题',
    hint: '30 天前归档穿透',
    items: (server?.archived ?? [])
      .filter((r: SearchArchiveHit) => archiveInScope(r, scope, targetProject))
      .slice(0, QUICK_MOST.archive)
      .map((r: SearchArchiveHit) => ({
        id: `a:${r.key}`, kind: 'archive' as const, title: r.title, sub: r.project || r.essence || (input.hasButler ? '管家' : ''), meta: daysAgo(r.at, input.now), number: r.number,
        to: archivePath(r.key), fetch: true,
      })),
  };
  const cleanQ: string = queryText.trim();
  const all: QuickSection = {
    key: 'all', label: '',
    items: [{ id: 'all', kind: 'all', title: `在搜索页看“${cleanQ}”的全部结果`, sub: '', meta: '', number: null, to: `/search?q=${encodeURIComponent(cleanQ)}` }],
  };
  const numbered: boolean = terms.some((x: SearchTerm) => x.number !== null);
  const exactLocal: boolean = local.some((e: IndexedTopic) => terms.some((x: SearchTerm) => x.number !== null && x.number === e.number));
  const exactOld: boolean = archive.items.some((i: QuickItem) => terms.some((x: SearchTerm) => x.number !== null && x.number === i.number));
  const order: QuickSection[] = numbered && !exactLocal && exactOld
    ? [archive, topics, projectHits, appHits, pages, memory, turns]
    : [topics, projectHits, appHits, pages, memory, turns, archive];
  return [...order, all].filter((s: QuickSection) => s.items.length);
}

/** 超大分组渐进渲染切片：单组 ≤ QUICK_SCOPED_RENDER_THRESHOLD 条时直接全量露出；超出时按 limit 分批截断并返回剩余计数 */
export function sliceVisibleSections(
  sections: readonly QuickSection[],
  limit: number = QUICK_SCOPED_RENDER_BATCH,
): VisibleSectionsSlice {
  const cap: number = Math.max(1, limit);
  let totalHidden = 0;
  const out: VisibleQuickSection[] = sections.map((s: QuickSection) => {
    const totalCount: number = s.items.length;
    if (totalCount <= QUICK_SCOPED_RENDER_THRESHOLD || totalCount <= cap) {
      return { ...s, totalCount, hiddenCount: 0 };
    }
    const hiddenCount: number = totalCount - cap;
    totalHidden += hiddenCount;
    return { ...s, items: s.items.slice(0, cap), totalCount, hiddenCount };
  });
  return { sections: out, hasMore: totalHidden > 0, totalHidden };
}

/** 拍平成上下键走的一列 */
export const flatItems = (sections: readonly QuickSection[]): QuickItem[] => sections.flatMap((s: QuickSection) => s.items);

/** 上下键：越界绕回 */
export function moveIndex(i: number, delta: number, n: number): number {
  if (n <= 0) return 0;
  return (((i + delta) % n) + n) % n;
}

export interface QuickSwitchStepResult {
  active: number;
  renderLimit: number;
  expanded: boolean;
}

/**
 * 渐进展开后的选中项锚定：展开更多隐藏条目时，若先前选中项位于后续分组，保持停留在同一条 ID 上不跳项。
 */
export function keepActiveAfterExpand(
  sections: readonly QuickSection[],
  prevLimit: number,
  nextLimit: number,
  prevPick: number,
): number {
  const prevItems: QuickItem[] = flatItems(sliceVisibleSections(sections, prevLimit).sections);
  const picked: QuickItem | undefined = prevItems[prevPick];
  if (!picked) return 0;
  const nextItems: QuickItem[] = flatItems(sliceVisibleSections(sections, nextLimit).sections);
  const idx: number = nextItems.findIndex((it: QuickItem) => it.id === picked.id);
  return idx >= 0 ? idx : Math.min(prevPick, Math.max(nextItems.length - 1, 0));
}

/**
 * 方向键单步移动（支持超 40 条分批渐进渲染）：
 * 按 ↓ 走到任意仍有隐藏条目的分组末尾时，立即为该组追加下一批并平滑进入下一条隐藏项，
 * 避免跳过隐藏项先走到后续分组，再在列表末尾跳回中段。
 */
export function stepQuickSwitchIndex(
  sections: readonly QuickSection[],
  currentLimit: number,
  currentPick: number,
  delta: 1 | -1,
  batch: number = QUICK_SCOPED_RENDER_BATCH,
): QuickSwitchStepResult {
  const sliced: VisibleSectionsSlice = sliceVisibleSections(sections, currentLimit);
  const items: QuickItem[] = flatItems(sliced.sections);
  if (!items.length) return { active: 0, renderLimit: currentLimit, expanded: false };

  const pick: number = Math.max(0, Math.min(currentPick, items.length - 1));
  if (delta > 0) {
    let offset = 0;
    for (const sec of sliced.sections) {
      const endIdx: number = offset + sec.items.length - 1;
      if (pick >= offset && pick <= endIdx) {
        if (pick === endIdx && sec.hiddenCount > 0) {
          const nextLimit: number = currentLimit + Math.max(1, batch);
          const nextItems: QuickItem[] = flatItems(sliceVisibleSections(sections, nextLimit).sections);
          const curId: string = items[pick].id;
          const anchor: number = nextItems.findIndex((it: QuickItem) => it.id === curId);
          const nextActive: number = anchor >= 0
            ? Math.min(anchor + 1, nextItems.length - 1)
            : Math.min(pick + 1, nextItems.length - 1);
          return { active: nextActive, renderLimit: nextLimit, expanded: true };
        }
        break;
      }
      offset += sec.items.length;
    }
  }

  return {
    active: moveIndex(pick, delta, items.length),
    renderLimit: currentLimit,
    expanded: false,
  };
}
