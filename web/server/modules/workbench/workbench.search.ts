/**
 * 搜索（v68，GET /api/search）：几个词都要中（shared/search.ts 拆词），按会话聚合。门面类（workbench.query.service.ts）转过来。
 *
 * - 轮次：至少一个词在这一轮正文里，其余的词在正文或这个话题的标题、号、专项名、群名里（“T514 报错”：号对上 514、正文有“报错”）。
 *   只有用户那一轮去读 data 里的 display（改过的话），别的轮次只读 body（Agent 的轮次 data 里是步骤、产物，不用展开它）；
 *   小写后的正文在 lateral 里用 offset 0 算一次，几个词共用（不加的话每个词各算一遍 lower：1000 个话题、1.4 万轮、23 MB 正文的
 *   进程内 PGlite 上，三个词从约 770 毫秒降到约 320 毫秒）。
 * - 话题：每个词都中号、标题、要点、专项名或群名，且至少一个词中在话题自己的号、标题、要点或群名上（只中专项名的算专项命中）。
 * - 专项：名字或目标里每个词都中（写成 T 号的不找专项）。
 * - 历史话题目录（settings 条目 topic_archive，超过 30 天、网页上已删的话题）：在这里按同一套说法筛，网页上还在的不重复列。
 * 不带 v=2 的旧页面照旧拿平铺的 SearchHit[]（legacyHits）。
 */
import { sql, type SQL } from 'drizzle-orm';
import {
  SEARCH_ARCHIVE_MOST,
  SEARCH_GROUPS_MOST,
  SEARCH_PROJECTS_MOST,
  SEARCH_TURNS_SHOWN,
  type SearchArchiveHit,
  type SearchField,
  type SearchGroup,
  type SearchHit,
  type SearchProjectHit,
  type SearchResult,
  type SearchTurnHit,
  type TopicArchiveRow,
  type TopicKind,
} from '@shared/api.interface';
import { searchTerms, termsHitTopic, type SearchTerm } from '@shared/search';
import type { Executes } from './workbench.guard';
import { arr, asRows, num, obj, safeJson, str } from './workbench.util';

/** 一轮给人看的正文：用户那一轮是改过的 display（没有就是 body），别的轮次就是 body。先 `|| ''` 见 workbench.snapshot.ts 的说明 */
const BODY = sql.raw(`(case when u.role = 'owner' then coalesce(nullif(u.data->>'display', ''), u.body) else u.body end || '')`);
/** 一轮的时刻：结束、开始，都没有就是写进库的时刻 */
const TURN_AT = sql.raw(`coalesce(case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::float8 end,
  case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::float8 end, extract(epoch from u._updated_at))`);
const KIND = sql.raw(`coalesce(nullif(t.data->>'kind', ''), 'topic')`);
/** 一个话题最多看几个（话题级的候选）；命中处前面留几个字、一共截几个字 */
const TOPIC_ROWS = 80;
const SNIP_BEFORE = 40;
const SNIP_CHARS = 120;

interface TurnRow {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  project_key: string | null;
  seq: number;
  role: string;
  by: string | null;
  snippet: string | null;
  at: number;
  n: number;
  last: number;
}
interface TopicRow {
  topic_key: string;
  number: number | null;
  title: string;
  kind: string;
  project_key: string | null;
  at: number;
  ltitle: string;
  lgist: string;
  lproject: string;
  lchat: string;
}
interface ProjectRow {
  key: string;
  title: string;
  status: string;
  goal: string | null;
  at: number;
}

const kindOf = (v: string): TopicKind => (v === 'butler' ? 'butler' : v === 'lead' ? 'lead' : 'topic');
const oneLine = (s: string | null): string => str(s).replace(/\s+/gu, ' ').trim();
const any = (parts: SQL[]): SQL => sql`(${sql.join(parts, sql` or `)})`;
const all = (parts: SQL[]): SQL => sql`(${sql.join(parts, sql` and `)})`;

/** 这个词在话题这一级（标题、专项名、群名，号）算不算中：轮次的“其余的词”用它 */
function topicSide(t: SearchTerm): SQL {
  if (t.code) return sql`t.number = ${t.number}`;
  const text: SQL = sql`position(${t.text} in x.tlow) > 0`;
  return t.number !== null ? sql`(t.number = ${t.number} or ${text})` : text;
}

/** 历史话题目录里的一行；形状不对的丢掉 */
function archiveRow(v: unknown): TopicArchiveRow | null {
  const o: Record<string, unknown> = obj(v);
  const key: string = str(o.key);
  if (!key) return null;
  const n: number = num(o.number);
  return { key, number: n > 0 ? n : null, title: str(o.title), project: str(o.project), essence: str(o.essence), at: num(o.at) };
}

export class SearchReads {
  /** 历史话题目录按 rev 留在内存里：rev 没变不再整行取 */
  private archive: { rev: string; rows: TopicArchiveRow[] } = { rev: '', rows: [] };
  private readonly db: Executes;

  constructor(db: Executes) {
    this.db = db;
  }

  /** v68：按会话聚合的搜索；aborted（页面已经不要这次了）为真时不再起后面的查询 */
  async search(q: string, aborted: () => boolean = () => false, node = ''): Promise<SearchResult> {
    const terms: SearchTerm[] = searchTerms(q);
    const empty: SearchResult = { terms: terms.map((t: SearchTerm) => t.text), groups: [], projects: [], archived: [], more: false };
    if (!terms.length) return empty;
    // 轮次那条最慢，单独一条；话题、专项、目录轻，排在另一条上：一次搜索最多占两条库连接
    const [turnRows, side] = await Promise.all([
      this.turnRows(terms, node),
      (async () => {
        const topics: TopicRow[] = await this.topicRows(terms, node);
        if (aborted()) return { topics, projects: [] as ProjectRow[], archived: [] as TopicArchiveRow[] };
        const projects: ProjectRow[] = node || terms.some((t: SearchTerm) => t.code) ? [] : await this.projectRows(terms);
        const archived: TopicArchiveRow[] = node ? [] : await this.archiveRows(terms);
        return { topics, projects, archived };
      })(),
    ]);
    const groups: SearchGroup[] = this.merge(terms, turnRows, side.topics);
    const live: Set<string> = await this.liveKeys(side.archived.map((r: TopicArchiveRow) => r.key));
    return {
      ...empty,
      groups: groups.slice(0, SEARCH_GROUPS_MOST),
      more: groups.length > SEARCH_GROUPS_MOST,
      projects: side.projects.map(
        (p: ProjectRow): SearchProjectHit => ({
          key: p.key,
          title: p.title,
          goal: oneLine(p.goal),
          status: p.status,
          fields: [
            ...(terms.some((t: SearchTerm) => p.title.toLowerCase().includes(t.text)) ? (['title'] as const) : []),
            ...(terms.some((t: SearchTerm) => str(p.goal).toLowerCase().includes(t.text)) ? (['goal'] as const) : []),
          ],
          at: num(p.at),
        }),
      ),
      archived: side.archived
        .filter((r: TopicArchiveRow) => !live.has(r.key))
        .slice(0, SEARCH_ARCHIVE_MOST)
        .map((r: TopicArchiveRow): SearchArchiveHit => ({ ...r })),
    };
  }

  /** 旧页面（不带 v=2）：平铺成以前的 SearchHit[]，号对上的、话题级命中的在前（seq 为 null），再是命中的轮次，各自新的在前 */
  async legacy(q: string, limit: number, node = ''): Promise<SearchHit[]> {
    const n: number = Math.min(Math.max(Math.floor(limit) || 30, 1), 100);
    const found: SearchResult = await this.search(q, () => false, node);
    const head = (g: SearchGroup): SearchHit => ({
      topic_key: g.topic_key, number: g.number, title: g.title, kind: g.kind, project_key: g.project_key,
      seq: null, role: null, by: null, snippet: g.title, at: g.at,
    });
    const titles: SearchHit[] = found.groups.filter((g: SearchGroup) => g.fields.length).map(head);
    const turns: SearchHit[] = found.groups
      .flatMap((g: SearchGroup) =>
        g.hits.map((h: SearchTurnHit): SearchHit => ({
          topic_key: g.topic_key, number: g.number, title: g.title, kind: g.kind, project_key: g.project_key,
          seq: h.seq, role: h.role, by: h.by, snippet: h.snippet, at: h.at,
        })),
      )
      .sort((a: SearchHit, b: SearchHit) => b.at - a.at);
    return [...titles, ...turns].slice(0, n);
  }

  /** 命中的轮次：按会话数好，最新的 SEARCH_GROUPS_MOST+1 个会话各取最新的 SEARCH_TURNS_SHOWN 轮，带命中处的一段 */
  private async turnRows(terms: SearchTerm[], node = ''): Promise<TurnRow[]> {
    const inBody: SQL[] = terms.map((t: SearchTerm) => sql`position(${t.text} in x.low) > 0`);
    const each: SQL[] = terms.map((t: SearchTerm, i: number) => sql`(${inBody[i]} or ${topicSide(t)})`);
    const firstAt: SQL = sql.join(terms.map((t: SearchTerm) => sql`nullif(position(${t.text} in lower(${BODY})), 0)`), sql`, `);
    const res = await this.db.execute(sql`with m as (
        select u.key, u.topic_key, u.seq, ${TURN_AT} as at
        from turns u join topics t on t.key = u.topic_key left join projects p on p.key = t.project_key
        cross join lateral (select lower(${BODY}) as low,
          lower(t.title || ' ' || coalesce(p.title, '') || ' ' || coalesce(t.data->'chat'->>'name', '')) as tlow offset 0) x
        where coalesce(t.data->>'node', '') = ${node} and ${any(inBody)} and ${all(each)} and (u.data->>'merged') is distinct from 'true'
      ), g as (
        select topic_key, count(*)::int as n, max(at) as last from m group by topic_key order by last desc limit ${SEARCH_GROUPS_MOST + 1}
      ), r as (
        select m.key, m.topic_key, m.at, row_number() over (partition by m.topic_key order by m.at desc, m.seq desc) as rk
        from m join g on g.topic_key = m.topic_key
      )
      select r.topic_key, t.number, t.title, ${KIND} as kind, t.project_key, u.seq, u.role, u.data->>'by' as by, r.at, g.n, g.last,
        substring(${BODY} from greatest(coalesce(least(${firstAt}), 1) - ${SNIP_BEFORE}, 1) for ${SNIP_CHARS}) as snippet
      from r join g on g.topic_key = r.topic_key join turns u on u.key = r.key join topics t on t.key = r.topic_key
      where r.rk <= ${SEARCH_TURNS_SHOWN}
      order by g.last desc, r.topic_key, r.rk`);
    return asRows<TurnRow>(res);
  }

  /** 话题级候选：每个词都中号或标题、要点、专项名、群名里的一样（细分哪样中了、自己的字段有没有中，在 merge 里算） */
  private async topicRows(terms: SearchTerm[], node = ''): Promise<TopicRow[]> {
    const each: SQL[] = terms.map((t: SearchTerm) => {
      const text: SQL = sql`position(${t.text} in (y.ltitle || ' ' || y.lgist || ' ' || y.lproject || ' ' || y.lchat)) > 0`;
      if (t.code) return sql`t.number = ${t.number}`;
      return t.number !== null ? sql`(t.number = ${t.number} or ${text})` : text;
    });
    const res = await this.db.execute(sql`select t.key as topic_key, t.number, t.title, ${KIND} as kind, t.project_key, t.updated_at as at,
        y.ltitle, y.lgist, y.lproject, y.lchat
      from topics t left join projects p on p.key = t.project_key
      cross join lateral (select lower(t.title) as ltitle,
        lower(coalesce(t.data->'gist'->>'essence', '') || ' ' || coalesce(t.data->'gist'->>'goal', '')) as lgist,
        lower(coalesce(p.title, '')) as lproject, lower(coalesce(t.data->'chat'->>'name', '')) as lchat) y
      where coalesce(t.data->>'node', '') = ${node} and ${all(each)}
      order by t.updated_at desc limit ${TOPIC_ROWS}`);
    return asRows<TopicRow>(res);
  }

  private async projectRows(terms: SearchTerm[]): Promise<ProjectRow[]> {
    const each: SQL[] = terms.map((t: SearchTerm) => sql`position(${t.text} in z.low) > 0`);
    const res = await this.db.execute(sql`select p.key, p.title, p.status, p.data->>'goal' as goal, p.updated_at as at
      from projects p cross join lateral (select lower(p.title || ' ' || coalesce(p.data->>'goal', '')) as low) z
      where ${all(each)}
      order by p.updated_at desc limit ${SEARCH_PROJECTS_MOST}`);
    return asRows<ProjectRow>(res);
  }

  /** 历史话题目录里中的（号对上的在前，其余新的在前）；Covey 没推过目录（旧 Covey）就没有 */
  private async archiveRows(terms: SearchTerm[]): Promise<TopicArchiveRow[]> {
    const head = asRows<{ rev: string | null }>(await this.db.execute(sql`select value->>'rev' as rev from sync_state where name = 'topic_archive'`))[0];
    if (!head) return [];
    const rev: string = str(head.rev);
    if (rev !== this.archive.rev || !rev) {
      const row = asRows<{ value: unknown }>(await this.db.execute(sql`select value from sync_state where name = 'topic_archive'`))[0];
      const value: Record<string, unknown> = obj(typeof row?.value === 'string' ? safeJson(row.value) : row?.value);
      const rows: TopicArchiveRow[] = arr<unknown>(obj(value.data).topics).map(archiveRow).filter((r): r is TopicArchiveRow => r !== null);
      this.archive = { rev, rows };
    }
    const exact = (r: TopicArchiveRow): boolean => terms.some((t: SearchTerm) => t.number !== null && t.number === r.number);
    return this.archive.rows
      .filter((r: TopicArchiveRow) => termsHitTopic(terms, r.number, `${r.title} ${r.project} ${r.essence}`.toLowerCase()))
      .sort((a: TopicArchiveRow, b: TopicArchiveRow) => Number(exact(b)) - Number(exact(a)) || b.at - a.at)
      .slice(0, SEARCH_ARCHIVE_MOST * 2);
  }

  /** 这些话题里网页上还在的（目录推得比话题删得慢一拍时，不重复列） */
  private async liveKeys(keys: string[]): Promise<Set<string>> {
    if (!keys.length) return new Set<string>();
    const res = await this.db.execute(sql`select key from topics where key in (${sql.join(keys.map((k: string) => sql`${k}`), sql`, `)})`);
    return new Set<string>(asRows<{ key: string }>(res).map((r: { key: string }) => r.key));
  }

  /** 并成一会话一组：号对上的话题最前（“T514 报错”先是 T514 自己里说报错的那几轮），再是话题级命中的，再是只有轮次命中的；
   *  同一档新的在前 */
  private merge(terms: SearchTerm[], turnRows: TurnRow[], topicRows: TopicRow[]): SearchGroup[] {
    const groups = new Map<string, SearchGroup>();
    for (const r of topicRows) {
      const own: SearchField[] = [];
      const fields: SearchField[] = [];
      const numHit: boolean = terms.some((t: SearchTerm) => t.number !== null && t.number === r.number);
      if (numHit) own.push('number');
      if (terms.some((t: SearchTerm) => !t.code && r.ltitle.includes(t.text))) own.push('title');
      if (terms.some((t: SearchTerm) => !t.code && r.lgist.includes(t.text))) own.push('gist');
      if (terms.some((t: SearchTerm) => !t.code && r.lchat.includes(t.text))) own.push('chat');
      if (!own.length) continue; // 只中专项名：算专项命中，不把专项里每个话题都列一遍
      fields.push(...own);
      if (terms.some((t: SearchTerm) => !t.code && r.lproject.includes(t.text))) fields.push('project');
      groups.set(r.topic_key, {
        topic_key: r.topic_key, number: r.number, title: r.title, kind: kindOf(r.kind), project_key: r.project_key || null,
        fields, count: 0, hits: [], at: num(r.at),
      });
    }
    for (const r of turnRows) {
      const g: SearchGroup = groups.get(r.topic_key) ?? {
        topic_key: r.topic_key, number: r.number, title: r.title, kind: kindOf(r.kind), project_key: r.project_key || null,
        fields: [], count: 0, hits: [], at: 0,
      };
      g.count = num(r.n);
      g.at = Math.max(g.at, num(r.last));
      g.hits.push({ seq: num(r.seq), role: str(r.role), by: r.by ?? null, snippet: oneLine(r.snippet), at: num(r.at) });
      groups.set(r.topic_key, g);
    }
    const exact = (g: SearchGroup): boolean => g.kind === 'topic' && terms.some((t: SearchTerm) => t.number !== null && t.number === g.number);
    const tier = (g: SearchGroup): number => (exact(g) ? 0 : g.fields.length ? 1 : 2);
    return [...groups.values()].sort((a: SearchGroup, b: SearchGroup) => tier(a) - tier(b) || b.at - a.at);
  }
}
