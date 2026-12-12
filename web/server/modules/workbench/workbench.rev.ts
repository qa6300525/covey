/**
 * K1（T1082）：快照的数据版本 data_rev。页面带 ?rev= 来问“变了没有”，没变服务端只回 unchanged。
 *
 * 版本串是两段：`<计数>-<最近改动的毫秒>`，整串在 SQL 里算（REV_SQL），快照的单条查询（workbench.snapshot.ts 的 snapshotFor）
 * 和回执随带条目后的 readRev 用同一个表达式，两边的写法永远一样。
 * - 计数：sync_state 里 data_rev 一行（{n, base}），Covey 推来的东西让快照变了（写进或删掉专项、话题、轮次、问题、asks）时由
 *   WorkbenchSyncService 加一，写成 `<base>.<n>`（base 不合规矩时只写 n，没有这一行是 0）。删掉的行只能靠它看出来。
 * - 最近改动的毫秒：专项、话题、轮次、问题四张表 _updated_at 的最大值和 asks 那一行的 _updated_at（都有索引或只有几行，各是一次索引取末尾）。
 *   数据写进去了、计数却没加上（加一那条语句排队超时、进程在两条语句之间被杀、Covey 重推同一批全被 rev 跳过）时，它也会变，
 *   带 rev 的页面不会一直拿到 unchanged。
 * T1082 二期：版本串的第二段从 36 进制改成十进制毫秒（整串都在 SQL 里算）；旧页面手里的旧串对不上，只会多取一次，之后照常命中。
 */
import { sql } from 'drizzle-orm';
import type { Executes } from './workbench.guard';
import { asRows, missingTable, obj, str } from './workbench.util';

export interface RevNow {
  rev: string;
  syncedAt: string | null;
}

const REV_HEAD = `(select
    (case when jsonb_typeof(d.v->'n') = 'number' then
      case when (d.v->>'n')::numeric >= 1 then
        (case when coalesce(d.v->>'base', '') ~ '^[0-9a-z]{1,16}$' then (d.v->>'base') || '.' else '' end) || floor((d.v->>'n')::numeric)::bigint::text
      else '0' end
    else '0' end)
    || '-' || coalesce(floor(extract(epoch from greatest(
      (select max(_updated_at) from projects),
      (select max(_updated_at) from topics),
      (select max(_updated_at) from turns),
      (select max(_updated_at) from questions),
      (select _updated_at from sync_state where name = 'asks')`;

const REV_TAIL = `)) * 1000)::bigint::text, '0')
  from (select (select value from sync_state where name = 'data_rev') as v) d)`;

/** 现在的版本串（含 room_read_state，跨端更新已读水位后另一端快照轮询立即感知） */
export const REV_SQL = sql.raw(`${REV_HEAD},
      (select max(_updated_at) from room_read_state)${REV_TAIL}`);

/** 未建 room_read_state 表的旧库降级版本串（42P01 优雅降级） */
export const REV_SQL_NO_READS = sql.raw(`${REV_HEAD}${REV_TAIL}`);

/** 按数据库连接实例记忆缺 room_read_state 表的库，避免多库测试互相污染 */
const noReadTableDbs = new WeakSet<object>();

/** sync_state 里 last_sync 一行的值 → synced_at（ISO 串）；没有是 null */
export function syncedOf(v: unknown): string | null {
  let raw: unknown = v;
  if (typeof v === 'string') {
    try {
      raw = JSON.parse(v);
    } catch {
      raw = null;
    }
  }
  return str(obj(raw).at) || null;
}

/** 现在的 data_rev 和 synced_at：一条查询；旧库缺 room_read_state（42P01）自动降级 */
export async function readRev(db: Executes): Promise<RevNow> {
  const query = (withReads: boolean): Promise<unknown> =>
    db.execute(sql`select ${withReads ? REV_SQL : REV_SQL_NO_READS} as rev, (select value from sync_state where name = 'last_sync') as synced`);
  const useReads = !noReadTableDbs.has(db as object);
  let res: unknown;
  try {
    res = await query(useReads);
  } catch (e: unknown) {
    if (useReads && missingTable(e)) {
      noReadTableDbs.add(db as object);
      res = await query(false);
    } else {
      throw e;
    }
  }
  const row = asRows<{ rev: string | null; synced: unknown }>(res)[0];
  return { rev: str(row?.rev) || '0-0', syncedAt: syncedOf(row?.synced) };
}
