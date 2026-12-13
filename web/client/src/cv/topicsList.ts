/** 话题列表分组（T1022 + v59 置顶）：先是主人钉住的「置顶」，再是「要你处理」「在做」两组，再是其余话题按最近活动排 */
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import type { Asks } from './projectData';
import { statusGroups, type StatusRow } from './statusGroups';
import { pinnedTopics } from '@client/src/data/topicPins';

export type TopicFilter = 'all' | 'act' | 'running' | 'result';
export const FILTERS: { key: TopicFilter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'act', label: '要你处理' },
  { key: 'running', label: '在做' },
  { key: 'result', label: '有结果' },
];

export interface ListRow {
  key: string;
  to: string;
  kind: StatusRow['kind'];
  tone: string;
  title: string;
  sub: string;
  number: number | null;
  avatar?: string;
  at?: number;
  plan?: string;
  unseen: boolean;
}

export interface ListSection {
  key: 'pinned' | 'act' | 'running' | 'recent' | 'archived' | 'found';
  label: string;
  rows: ListRow[];
}

interface TopicsView {
  sections: ListSection[];
  counts: Record<TopicFilter, number>;
}

type Snap = Pick<SnapshotResponse, 'topics' | 'projects' | 'questions'>;

function plainPreview(text: string): string {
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

const fromStatus = (r: StatusRow, unseen: boolean): ListRow => ({
  key: r.key, to: r.to, kind: r.kind, tone: r.tone, title: r.title, sub: r.sub, number: r.number, avatar: r.avatar,
  at: r.tone === 'running' ? undefined : r.since, plan: r.plan, unseen,
});

export function matches(t: Pick<SnapshotTopic, 'title' | 'number'>, q: string): boolean {
  const s: string = q.trim().toLowerCase();
  if (!s) return true;
  const n: string | null = /^t?(\d+)$/u.exec(s)?.[1] ?? null;
  if (n !== null && t.number !== null && String(t.number) === n) return true;
  return t.title.toLowerCase().includes(s);
}

export function recentSub(t: SnapshotTopic, projects: readonly SnapshotProject[], word: string): string {
  const p: SnapshotProject | undefined = t.project_key ? projects.find((x: SnapshotProject) => x.key === t.project_key) : undefined;
  const parts: string[] = [word, p?.title ?? '', plainPreview(t.latest || '')].filter((x: string) => x.length > 0);
  return parts.join(' · ');
}

export function topicsView(
  snap: Snap,
  a: Asks,
  running: SnapshotTopic[],
  filter: TopicFilter,
  query: string,
  toneOf: (t: SnapshotTopic) => string,
  wordOf: (t: SnapshotTopic) => string,
): TopicsView {
  const g = statusGroups(a, snap, running.filter((t: SnapshotTopic) => !t.archived));
  const allTopics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  const topics: SnapshotTopic[] = allTopics.filter((t: SnapshotTopic) => !t.archived);
  const archivedList: SnapshotTopic[] = allTopics.filter((t: SnapshotTopic) => !!t.archived);
  const seen = new Map<string, SnapshotTopic>(snap.topics.map((t: SnapshotTopic) => [t.key, t]));
  const unseenOf = (key: string): boolean => !!seen.get(key)?.unseen;
  const act: ListRow[] = g.act.map((r: StatusRow) => fromStatus(r, unseenOf(r.key)));
  const run: ListRow[] = g.running.map((r: StatusRow) => fromStatus(r, unseenOf(r.key)));
  const pins: SnapshotTopic[] = pinnedTopics(topics);
  const listed = new Set<string>([...act, ...run].map((r: ListRow) => r.key).concat(pins.map((t: SnapshotTopic) => t.key)));
  const recentRow = (t: SnapshotTopic): ListRow => ({
    key: t.key, to: `/topics/${encodeURIComponent(t.key)}`, kind: 'topic', tone: toneOf(t), title: t.title,
    sub: recentSub(t, snap.projects, t.gist?.essence || wordOf(t)), number: t.number, at: t.updated_at, unseen: t.unseen,
  });
  const byRecent = (x: SnapshotTopic, y: SnapshotTopic): number => y.updated_at - x.updated_at || (y.number ?? 0) - (x.number ?? 0);
  const rest: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !listed.has(t.key)).sort(byRecent);
  const results: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => t.unseen).sort(byRecent);
  const counts: Record<TopicFilter, number> = { all: topics.length, act: act.length, running: run.length, result: results.length };
  const q: string = query.trim();
  if (q) {
    const found: ListRow[] = allTopics.filter((t: SnapshotTopic) => matches(t, q)).sort(byRecent).map(recentRow);
    return { sections: [{ key: 'found', label: '找到的话题', rows: found }], counts };
  }
  if (filter === 'act') return { sections: [{ key: 'act', label: '要你处理', rows: act }], counts };
  if (filter === 'running') return { sections: [{ key: 'running', label: '在做', rows: run }], counts };
  if (filter === 'result') return { sections: [{ key: 'recent', label: '有结果，还没看', rows: results.map(recentRow) }], counts };
  const sections: ListSection[] = [];
  if (pins.length) sections.push({ key: 'pinned', label: '置顶', rows: pins.map(recentRow) });
  if (act.length) sections.push({ key: 'act', label: '要你处理', rows: act });
  if (run.length) sections.push({ key: 'running', label: '在做', rows: run });
  sections.push({ key: 'recent', label: sections.length ? '其余话题' : '全部话题', rows: rest.map(recentRow) });
  if (archivedList.length) sections.push({ key: 'archived', label: '已归档', rows: archivedList.sort(byRecent).map(recentRow) });
  return { sections, counts };
}
