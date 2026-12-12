/** 看板右栏的「最近交付」（GET /api/stats）和专项报告（GET /api/projects/:key/report） */
import { sql } from 'drizzle-orm';
import type { ReportResponse, StatsResponse } from '@shared/api.interface';
import { deliveriesOf } from '@shared/deliveries';
import type { Executes } from './workbench.guard';
import { asRows, num, obj } from './workbench.util';

const NUMF = (col: string, key: string) =>
  sql.raw(`case when jsonb_typeof(${col}->'${key}') = 'number' then (${col}->>'${key}')::float8 end`);

/** 统计和报告的读：门面类（workbench.query.service.ts）转过来 */
export class StatsReads {
  constructor(private readonly db: Executes) {}

  /**
   * 看板右栏「最近交付」（T973）：近 24 小时每个普通话题最近做完的一轮，正文开头（页面取第一句）、产物个数、交付的提交和上线。
   * 页面只画这一块（cv/BoardRail.tsx 的 Deliveries）：以前这里还算近 24 小时的 token、工作时长、等你、动态和本周用量，
   * 早就没有地方画了，那 6 条查询和本周用量快照的读取在 T1165 去掉。
   * 正文按字节取再转十六进制、在这里解码（同专项报告的 head_hex）：直接 left(body) 在现网上遇到过 22021 编码错误，把整个统计带成 500；
   * 查询出错时 .catch 给空，只是右栏不画最近交付。
   */
  async stats(node = ''): Promise<StatsResponse> {
    // 先按 ended_at 部分表达式索引（idx_turns_ended_at）筛出近 24 小时已完成的非 owner/event 轮次，
    // 再通过 NOT EXISTS 核验它是该话题最新一条非 owner/event 轮次，既彻底排除手动停止/后续失败话题又避免整表解压 turns.data
    const rows = await this.db.execute(sql`select t.key as topic_key, t.number, t.title,
        (u.data->>'ended_at')::double precision as at,
        encode(substring(convert_to(coalesce(u.body, ''), 'UTF8') from 1 for 900), 'hex') as head_hex,
        case when jsonb_typeof(u.data->'artifacts') = 'array' then jsonb_array_length(u.data->'artifacts') else 0 end as artifacts,
        coalesce(u.data->'delivery'->>'commit', '') as commit, coalesce(u.data->'delivery'->>'deployed', '') as deployed,
        case
          when nullif(btrim(coalesce(u.data->'delivery'->>'commit', '')), '') is not null
            or nullif(btrim(coalesce(u.data->'delivery'->>'deployed', '')), '') is not null
          then t.data->'delivery_state'
          else null
        end as delivery_state
      from turns u join topics t on t.key = u.topic_key
      where coalesce(t.data->>'node', '') = ${node}
        and u.role not in ('owner', 'event')
        and u.status = 'done'
        and jsonb_typeof(u.data->'ended_at') = 'number'
        and (u.data->>'ended_at')::double precision > extract(epoch from now()) - 86400
        and coalesce(t.data->>'kind', '') not in ('butler', 'lead')
        and coalesce(t.data->'view'->>'tone', t.data->>'tone', '') <> 'cancelled'
        and t.state <> '已停止'
        and not exists (
          select 1 from turns u2
          where u2.topic_key = u.topic_key
            and u2.role not in ('owner', 'event')
            and (u2.seq > u.seq or (u2.seq = u.seq and u2.key > u.key))
        )
      order by (u.data->>'ended_at')::double precision desc
      limit 200`).catch(() => []);
    return {
      deliveries: deliveriesOf(asRows<{ topic_key: string; number: number | null; title: string; at: number; head_hex: string | null; artifacts: number; commit: string; deployed: string; delivery_state?: unknown }>(rows)
        .map(({ head_hex: hex, ...r }) => ({ ...r, head: typeof hex === 'string' && hex ? Buffer.from(hex, 'hex').toString('utf8').replace(/\uFFFD/g, '') : '' }))),
    };
  }

  /** 专项报告：这个专项所有话题（含负责人）每一轮的起止、用时、token、预计用时，用户的话（role owner，画成菱形），加问题的提出和回答时间 */
  async report(key: string): Promise<ReportResponse> {
    const [turnRes, qRes] = await Promise.all([
      this.db.execute(sql`select t.key as topic_key, t.number, t.title, coalesce(nullif(t.data->>'kind', ''), 'topic') as kind,
          coalesce(t.data->>'harness', '') as harness, u.seq, u.role, u.status,
          ${NUMF('u.data', 'started_at')} as started_at, ${NUMF('u.data', 'ended_at')} as ended_at,
          coalesce(${NUMF('u.data', 'seconds')}, 0) as seconds, u.data->'usage' as usage,
          case when jsonb_typeof(u.data->'artifacts') = 'array' then jsonb_array_length(u.data->'artifacts') else 0 end as artifacts,
          case when jsonb_typeof(u.data->'artifacts') = 'array' then u.data->'artifacts'->0->>'name' end as artifact,
          ${NUMF('u.data', 'estimate_seconds')} as estimate_seconds,
          case when u.role = 'agent' and u.data->>'estimate_seconds' is not null then encode(substring(convert_to(u.body, 'UTF8') from 1 for 480), 'hex') end as head_hex
        from turns u join topics t on t.key = u.topic_key
        where t.project_key = ${key} and u.role <> 'event' order by u.seq asc limit 1200`),
      this.db.execute(sql`select t.key as topic_key, t.number, ${NUMF('q.data', 'asked_at')} as asked_at,
          ${NUMF('q.data', 'answered_at')} as answered_at, q.state, ${NUMF('q.data', 'closed_at')} as closed_at,
          coalesce(q.data->>'closed_by', '') as closed_by
        from questions q join topics t on t.key = q.topic_key where t.project_key = ${key}
        order by ${NUMF('q.data', 'asked_at')} desc nulls last limit 500`),
    ]);
    return {
      project_key: key,
      turns: asRows<ReportResponse['turns'][number] & { usage: unknown; head_hex?: string | null }>(turnRes).map(({ head_hex: headHex, ...r }) => ({
        ...r,
        number: r.number,
        seconds: num(r.seconds),
        usage: r.usage && typeof r.usage === 'object' ? obj(r.usage) : null,
        artifact: r.artifact ?? null,
        estimate_seconds: r.estimate_seconds === null || r.estimate_seconds === undefined ? null : num(r.estimate_seconds),
        // 按字节截的开头（在 SQL 里按字截正文，现网库会报编码错）：解出来，去掉截断的半个字
        head: typeof headHex === 'string' && headHex ? Buffer.from(headHex, 'hex').toString('utf8').replace(/\uFFFD+$/, '') || null : null,
      })),
      questions: asRows<ReportResponse['questions'][number]>(qRes).map((q) => ({
        ...q,
        asked_at: q.asked_at === null || q.asked_at === undefined ? null : num(q.asked_at),
        answered_at: q.answered_at === null || q.answered_at === undefined ? null : num(q.answered_at),
        closed_at: q.closed_at === null || q.closed_at === undefined ? null : num(q.closed_at),
        state: q.state || 'open',
        closed_by: q.closed_by || '',
      })),
    };
  }
}
