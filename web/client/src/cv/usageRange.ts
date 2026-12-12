// 用量页（T1010）选哪几天、那几天按话题 / 专项 / 模型 / Harness 怎么排：只放纯函数（node --test scripts/usage.test.mjs 直接测），
// 画在 UsagePage.tsx。日期都是 Covey 那台机器的自然日（2026-11-21），按日期本身算，和浏览器在哪个时区无关。
import type {
  UsageDay, UsageDetailDay, UsageDetailResponse, UsageFigures, UsageModelRef, UsageProjectRef, UsageResponse, UsageTopicRef,
} from '@shared/api.interface';

/** 工具条上的几段：今天、最近 7 / 30 / 90 天（含今天） */
export type Preset = 'today' | 7 | 30 | 90;
export const PRESETS: readonly Preset[] = ['today', 7, 30, 90];
export const presetWord = (p: Preset): string => (p === 'today' ? '今天' : `${p} 天`);

/** 选中的日子：from 到 to（含两头，一天时两个一样）；preset 是从哪一段来的，自定义的是 null */
export interface Range {
  from: string;
  to: string;
  preset: Preset | null;
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/u;
const DAY_MS = 86400000;
/** 真有这一天（2026-02-31 不算：Date 会把它挪成 03-03） */
const isDate = (v: unknown): v is string =>
  typeof v === 'string' && DATE_RE.test(v) && !Number.isNaN(Date.parse(`${v}T00:00:00Z`)) && new Date(`${v}T00:00:00Z`).toISOString().slice(0, 10) === v;
const addDays = (date: string, n: number): string => new Date(Date.parse(`${date}T00:00:00Z`) + n * DAY_MS).toISOString().slice(0, 10);
/** from 到 to 一共几天（含两头） */
export const spanDays = (from: string, to: string): number => Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY_MS) + 1;
export const isOneDay = (r: Range): boolean => r.from === r.to;

/** 能选的日子：最早是记录开始那天（Covey 说了 first）或推来的第一天，最晚是今天（推来的最后一天） */
export interface Bounds {
  min: string;
  max: string;
}
export function boundsOf(days: readonly UsageDay[], first: string | null): Bounds | null {
  if (!days.length) return null;
  const min: string = days[0].date;
  const max: string = days[days.length - 1].date;
  return { min: first && first > min && first <= max ? first : min, max };
}

const clampDate = (d: string, b: Bounds): string => (d < b.min ? b.min : d > b.max ? b.max : d);

/** 一段对应的日子：今天是 max 那一天，n 天是到今天为止的 n 天（记录开始之前的不算） */
export function presetRange(p: Preset, b: Bounds): Range {
  if (p === 'today') return { from: b.max, to: b.max, preset: p };
  return { from: clampDate(addDays(b.max, 1 - p), b), to: b.max, preset: p };
}

/** 自定义的日子收进能选的范围，前后颠倒的对调；整段都在外面就是 null */
export function customRange(from: string, to: string, b: Bounds): Range | null {
  if (!isDate(from) || !isDate(to)) return null;
  const [a, z] = from <= to ? [from, to] : [to, from];
  if (z < b.min || a > b.max) return null;
  return { from: clampDate(a, b), to: clampDate(z, b), preset: null };
}

const presetOf = (v: string | null): Preset | null => {
  if (v === 'today') return 'today';
  const n = Number(v);
  return n === 7 || n === 30 || n === 90 ? n : null;
};

/** 地址里的选择先（?r=today|7|30|90、?day=2026-11-21、?from=…&to=…，旧链接的 ?days=7），没有就用上次选的一段，再没有是今天 */
export function rangeOf(params: URLSearchParams, saved: string, b: Bounds): Range {
  const day: string | null = params.get('day');
  if (isDate(day)) {
    const r: Range | null = customRange(day, day, b);
    if (r) return r;
  }
  const from: string | null = params.get('from');
  const to: string | null = params.get('to');
  if (isDate(from) && isDate(to)) {
    const r: Range | null = customRange(from, to, b);
    if (r) return r;
  }
  const p: Preset | null = presetOf(params.get('r')) ?? presetOf(params.get('days')) ?? presetOf(saved);
  return presetRange(p ?? 'today', b);
}

/** 写回地址的参数 */
export function paramsOf(r: Range): Record<string, string> {
  if (r.preset !== null) return { r: String(r.preset) };
  return isOneDay(r) ? { day: r.from } : { from: r.from, to: r.to };
}

/** 一天时往前、往后挪一天；挪出能选的范围是 null */
export function stepDay(r: Range, by: number, b: Bounds): Range | null {
  const d: string = addDays(r.from, by);
  if (d < b.min || d > b.max) return null;
  return { from: d, to: d, preset: d === b.max ? 'today' : null };
}

/** 一天的时候图上画几天：前后两周 */
const DAY_WINDOW = 14;

/** 图上和每天的表里画哪几天：几天的范围就是它自己；一天时是包着它的 DAY_WINDOW 天（往后最多到今天、不够往前补，
 * 往前碰到记录开始那天、不够往后补；能选的一共不到 DAY_WINDOW 天就是全部） */
export function windowOf(r: Range, b: Bounds): { from: string; to: string } {
  if (!isOneDay(r)) return { from: r.from, to: r.to };
  const to: string = clampDate(addDays(r.from, Math.floor(DAY_WINDOW / 2) - 1), b);
  const from: string = clampDate(addDays(to, 1 - DAY_WINDOW), b);
  return { from, to: clampDate(addDays(from, DAY_WINDOW - 1), b) };
}

/** days 里落在 from 到 to 的那几天（旧的在前） */
export function daysIn<T extends UsageDay>(days: readonly T[], from: string, to: string): T[] {
  return days.filter((d: T) => d.date >= from && d.date <= to);
}

/** 旧 Covey 没推用量明细时，把按天的用量当成没有拆分的明细（话题、模型都是空的） */
export function plainDetail(u: UsageResponse): UsageDetailResponse {
  return { at: u.at, first: u.first, topics: [], models: [], projects: [], days: u.days.map((d: UsageDay): UsageDetailDay => ({ ...d, t: [], m: [] })) };
}

interface Totals extends UsageFigures {
  /** 这几天的话题（去重）；没有明细又是几天加起来的是 null（不能把每天的相加） */
  topics: number;
  exactTopics: boolean;
}

/** 几天的合计：话题按明细去重（没有话题的任务那一格不算，和每天的话题数同一个数法）；没有明细时一天的就是那天的，
 * 几天的看 Covey 算好的那段（spans），都没有不写 */
export function totalsOf(days: readonly UsageDetailDay[], detailed: boolean, spanTopics: number | null = null, refs: readonly UsageTopicRef[] = []): Totals {
  const z: Totals = { tasks: 0, topics: 0, tokens: 0, input: 0, cache: 0, output: 0, untracked: 0, exactTopics: true };
  const seen = new Set<number>();
  for (const d of days) {
    z.tasks += d.tasks;
    z.tokens += d.tokens;
    z.input += d.input;
    z.cache += d.cache;
    z.output += d.output;
    z.untracked += d.untracked;
    for (const c of d.t) if (refs[c[0]]?.key !== '') seen.add(c[0]);
  }
  if (detailed) z.topics = seen.size;
  else if (days.length === 1) z.topics = days[0].topics;
  else if (spanTopics !== null) z.topics = spanTopics;
  else z.exactTopics = false;
  return z;
}

/** 拆分的一行：名字（label 是 T 号这类前缀）、灰字（Harness、几个话题）、数、点了去哪（没有是 null） */
export interface Ranked {
  key: string;
  label: string;
  title: string;
  sub: string;
  tokens: number;
  tasks: number;
  link: string | null;
}

const projectTitle = (projects: readonly UsageProjectRef[], id: string): string =>
  projects.find((p: UsageProjectRef) => p.id === id)?.title || '未命名专项';

/** 话题在用量页上叫什么：管家、某专项的负责人、代答的对方、普通话题的 T 号和标题 */
export function topicName(t: UsageTopicRef, projects: readonly UsageProjectRef[]): { label: string; title: string } {
  if (!t.key) return { label: '', title: '未知话题' };
  if (t.kind === 'butler') return { label: '', title: '管家' };
  if (t.kind === 'lead') return { label: '', title: `${projectTitle(projects, t.project)} · 负责人` };
  if (t.kind === 'proxy') return { label: t.label, title: `代答 · ${t.title || '无标题'}` };
  return { label: t.label, title: t.title || '无标题' };
}

/** 点话题那一行去哪：管家去大厅，负责人去专项的对话，别的去话题页 */
export function topicLink(t: UsageTopicRef): string | null {
  if (!t.key) return null;
  if (t.kind === 'butler') return '/butler';
  if (t.kind === 'lead') return t.project ? `/projects/${encodeURIComponent(t.project)}/chat` : null;
  return `/topics/${encodeURIComponent(t.key)}`;
}

/** 模型在用量页上叫什么：没有名字的是那个 Harness 自己的默认模型 */
const modelName = (m: UsageModelRef): string => m.name || `${m.harness_title} 默认`;

const byTokens = (a: Ranked, b: Ranked): number => b.tokens - a.tokens || b.tasks - a.tasks || a.title.localeCompare(b.title);

/** 话题：这几天每个话题的 token 和任务数 */
export function rankTopics(d: UsageDetailResponse, days: readonly UsageDetailDay[]): Ranked[] {
  const sum = new Map<number, [number, number]>();
  for (const day of days) {
    for (const [i, tasks, tokens] of day.t) {
      const row: [number, number] = sum.get(i) ?? [0, 0];
      sum.set(i, [row[0] + tasks, row[1] + tokens]);
    }
  }
  return [...sum].map(([i, [tasks, tokens]]: [number, [number, number]]): Ranked => {
    const t: UsageTopicRef = d.topics[i];
    const name = topicName(t, d.projects);
    const sub: string = t.kind === 'topic' && t.project ? projectTitle(d.projects, t.project) : '';
    return { key: t.key || `#${i}`, ...name, sub, tokens, tasks, link: topicLink(t) };
  }).sort(byTokens);
}

/** 专项：每个专项（它的负责人和归进去的话题），加上管家、代答、没归专项的话题各一行；灰字写几个话题 */
export function rankProjects(d: UsageDetailResponse, days: readonly UsageDetailDay[]): Ranked[] {
  const rows = new Map<string, { title: string; link: string | null; tokens: number; tasks: number; topics: Set<number> }>();
  const group = (t: UsageTopicRef): [string, string, string | null] => {
    if (t.kind === 'butler') return ['butler', '管家', '/butler'];
    if (t.project) return [`p:${t.project}`, projectTitle(d.projects, t.project), `/projects/${encodeURIComponent(t.project)}`];
    if (t.kind === 'proxy') return ['proxy', '代答', null];
    return ['none', '未归入专项', null];
  };
  for (const day of days) {
    for (const [i, tasks, tokens] of day.t) {
      const [key, title, link] = group(d.topics[i]);
      const row = rows.get(key) ?? { title, link, tokens: 0, tasks: 0, topics: new Set<number>() };
      row.tokens += tokens;
      row.tasks += tasks;
      row.topics.add(i);
      rows.set(key, row);
    }
  }
  return [...rows].map(([key, r]): Ranked => ({
    key, label: '', title: r.title, sub: key === 'butler' ? '' : `${r.topics.size} 个话题`, tokens: r.tokens, tasks: r.tasks, link: r.link,
  })).sort(byTokens);
}

/** 模型：同一个模型名在几个 Harness 上跑的并成一行，灰字写是哪几个 Harness */
export function rankModels(d: UsageDetailResponse, days: readonly UsageDetailDay[]): Ranked[] {
  const rows = new Map<string, { tokens: number; tasks: number; harnesses: Map<string, number> }>();
  for (const day of days) {
    for (const [i, tasks, tokens] of day.m) {
      const m: UsageModelRef = d.models[i];
      const key: string = modelName(m);
      const row = rows.get(key) ?? { tokens: 0, tasks: 0, harnesses: new Map<string, number>() };
      row.tokens += tokens;
      row.tasks += tasks;
      row.harnesses.set(m.harness_title, (row.harnesses.get(m.harness_title) ?? 0) + tokens + tasks * 1e-6);
      rows.set(key, row);
    }
  }
  return [...rows].map(([key, r]): Ranked => ({
    key, label: '', title: key, tokens: r.tokens, tasks: r.tasks, link: null,
    sub: key.endsWith(' 默认') ? '' : [...r.harnesses].sort((a: [string, number], b: [string, number]) => b[1] - a[1]).map(([h]: [string, number]) => h).join('、'),
  })).sort(byTokens);
}

/** Harness：灰字写缓存命中 */
export function rankHarnesses(d: UsageDetailResponse, days: readonly UsageDetailDay[]): Ranked[] {
  const rows = new Map<string, { tokens: number; tasks: number; input: number; cache: number }>();
  for (const day of days) {
    for (const [i, tasks, tokens, input, cache] of day.m) {
      const key: string = d.models[i].harness_title;
      const row = rows.get(key) ?? { tokens: 0, tasks: 0, input: 0, cache: 0 };
      row.tokens += tokens;
      row.tasks += tasks;
      row.input += input;
      row.cache += cache;
      rows.set(key, row);
    }
  }
  return [...rows].map(([key, r]): Ranked => ({
    key, label: '', title: key, tokens: r.tokens, tasks: r.tasks, link: null,
    sub: r.input > 0 ? `缓存命中 ${Math.round((r.cache / r.input) * 100)}%` : '',
  })).sort(byTokens);
}

/** 一天里 token 最多的模型（每天那张表的「主要模型」）；那天没有是空串 */
export function topModel(d: UsageDetailResponse, day: UsageDetailDay): string {
  return rankModels(d, [day])[0]?.title ?? '';
}

/** 拆分的几种：页签上的字和怎么排 */
export const GROUPS = [
  { key: 'topic', word: '话题', rank: rankTopics },
  { key: 'project', word: '专项', rank: rankProjects },
  { key: 'model', word: '模型', rank: rankModels },
  { key: 'harness', word: 'Harness', rank: rankHarnesses },
] as const;
export type GroupKey = (typeof GROUPS)[number]['key'];
export const isGroup = (v: unknown): v is GroupKey => GROUPS.some((g) => g.key === v);

/** 月历的一页：从周一排起，每行 7 格，不是这个月的格是 null（month 从 1 起） */
export function monthGrid(year: number, month: number): (string | null)[][] {
  const first: Date = new Date(Date.UTC(year, month - 1, 1));
  const lead: number = (first.getUTCDay() + 6) % 7;
  const count: number = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const cells: (string | null)[] = [...Array<null>(lead).fill(null)];
  for (let i = 1; i <= count; i += 1) cells.push(new Date(Date.UTC(year, month - 1, i)).toISOString().slice(0, 10));
  while (cells.length % 7) cells.push(null);
  const rows: (string | null)[][] = [];
  for (let i = 0; i < cells.length; i += 7) rows.push(cells.slice(i, i + 7));
  return rows;
}

/** 前一个月、后一个月 */
export const shiftMonth = (year: number, month: number, by: number): [number, number] => {
  const at: number = year * 12 + (month - 1) + by;
  return [Math.floor(at / 12), (at % 12) + 1];
};
