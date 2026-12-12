/**
 * 跨端分房已读水位（room_read_state）读写与分房未读计数（数据约定 v83）：
 * - PUT /api/room/read：单调防回退 UPSERT（支持单条与最多 20 项批量），旧设备永远无法把新设备水位往回拉；
 *   read_at 夹在“库里现在 + 60 秒”和最新 room_at 里大的那个以内，时钟快的浏览器推不出未来水位；
 * - GET /api/snapshot：读全表 room_reads，按水位实时算出 butler、各活跃 lead:<pid>、activity 未读数（单房封顶 100），
 *   未写水位的房间默认返回 0 防红点风暴，activity 自动扣除已在原房读过的条目；
 * - 未迁移老库缺 room_read_state 表（42P01）时全程优雅降级，不报 500。
 */
import { BadRequestException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import {
  ROOM_KEY_RE,
  type RoomReadItemResponse,
  type RoomReadMark,
  type RoomReadResponse,
  type RoomReadUpsertItem,
} from '@shared/api.interface';
import type { Executes } from './workbench.guard';
import { asRows, missingColumn, missingTable, num, obj, str } from './workbench.util';

type Frag = ReturnType<typeof sql>;

/** 批量标已读一次最多提交多少个房间 */
export const ROOM_READ_BATCH_MAX = 20;
/** 单房未读上限（前端按 100 渲染为 99+） */
export const ROOM_UNREAD_CAP = 100;
/** 合法时间戳上限（公元 5000 年，秒） */
const MAX_READ_AT = 1e11;
/**
 * 水位最多比库里现在快多少秒。浏览器时钟快了、或者「全部标已读」拿本机时间当水位时，写进去的值会落在未来，
 * 之后这段时间里到的回答在所有设备上都算已读，而且单调写入退不回来。上限取“库里现在 + 这么多秒”和库里最新一条
 * room_at 里大的那个：Covey 主机时钟比库快时，读到最新一条仍然写得进去。
 */
export const READ_AT_FUTURE_SLACK_S = 60;

/** 负责人话题集合：兼容 topics.kind = 'lead' 与 projects.lead_topic_key 任一先同步落库 */
export const LEAD_TOPIC_KEYS_SQL: Frag = sql.raw(
  `(select key from topics where data->>'kind' = 'lead' union select data->>'lead_topic_key' as key from projects where coalesce(data->>'lead_topic_key', '') <> '')`,
);

/** 发到私聊的话题结论条件（匹配部分索引 idx_turns_relayed） */
export const RELAYED_SQL: Frag = sql.raw(`jsonb_typeof(u.data->'relayed_at') = 'number'`);

/** 统一时间线排序时刻（秒）：优先 v83 写入的 room_at，老数据回退旧 ROOM_AT 口径 */
export const EFF_ROOM_AT: Frag = sql.raw(`coalesce(
    case when jsonb_typeof(u.data->'room_at') = 'number' and (u.data->>'room_at')::double precision > 0
      then (u.data->>'room_at')::double precision end,
    case when jsonb_typeof(u.data->'relayed_at') = 'number' and (u.data->>'relayed_at')::double precision <> 0
      then (u.data->>'relayed_at')::double precision end,
    case when u.role = 'owner'
      then coalesce(case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::double precision end,
        case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::double precision end)
      else coalesce(nullif(case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::double precision end, 0),
        nullif(case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::double precision end, 0)) end,
    0)`);

/** 纯函数：与 EFF_ROOM_AT 同口径计算一轮的统一时间线排序时刻（秒），供同步写入原生 room_at 列 */
export function turnRoomAtOf(d: Record<string, unknown>, role = 'agent'): number {
  const pos = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : null);
  const nonZero = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) && v !== 0 ? v : null);
  const finite = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const ra: number | null = pos(d.room_at);
  if (ra !== null) return ra;
  const rel: number | null = nonZero(d.relayed_at);
  if (rel !== null) return rel;
  if (role === 'owner') return finite(d.started_at) ?? finite(d.ended_at) ?? 0;
  return nonZero(d.ended_at) ?? nonZero(d.started_at) ?? 0;
}

/** 幂等分批回填历史 turns.room_at（不改 _updated_at，不扰动增量游标），返回本批写入行数 */
export async function backfillTurnsRoomAt(db: Executes, batchSize = 1000): Promise<number> {
  const cap: number = Math.max(1, Math.min(5000, Math.floor(batchSize)));
  const res = await db.execute(sql`with todo as (
      select key from turns where room_at is null limit ${cap}
    )
    update turns u set room_at = ${EFF_ROOM_AT}
    from todo
    where u.key = todo.key and u.room_at is null
    returning u.key`);
  return asRows<{ key: string }>(res).length;
}

/** 独立私聊话题集合（非管家、非负责人、非群聊、非专项成员），供旧无 feed_scopes 数据兜底 */
export const INDEPENDENT_TOPIC_KEYS_SQL: Frag = sql.raw(
  `(select key from topics where coalesce(project_key, '') = '' and coalesce(nullif(data->>'kind', ''), 'topic') = 'topic' and coalesce(data->'chat'->>'key', '') = '')`,
);

/** 计算全部动态里一条轮次对应的原房 room_key（用于扣除原房已读） */
export function effectiveHomeRoomSql(butlerKey: string | null | Frag): Frag {
  const butlerExpr: Frag = typeof butlerKey === 'string' || butlerKey === null ? sql`${butlerKey ?? ''}` : butlerKey;
  return sql`case
    when u.data->>'home_room' = 'butler' then 'butler'
    when u.data->>'home_room' like 'lead:%' then u.data->>'home_room'
    when u.data->>'home_room' like 'topic:%' then
      case when coalesce(u.data->>'turn_project_key', '') <> ''
        then 'lead:' || (u.data->>'turn_project_key')
        else 'butler' end
    when u.topic_key = ${butlerExpr} then 'butler'
    when coalesce(t.project_key, '') <> '' then 'lead:' || t.project_key
    else 'butler'
  end`;
}

/**
 * 拼入单次快照 SQL（1q）的 room_reads 与 room_unread_turns 列：
 * - 表缺失降级（withReadState=false）直接返回空 JSON，不访问 room_read_state；
 * - 只算还有用的房间：butler、activity，以及专项还在 projects 表里的 lead:<pid>（已删专项的水位行不参与）；
 * - turns 只扫一遍：取这些房间里最低的水位，一次挑出比它新的非 owner/event 轮次，按 feed_scopes（旧数据按话题兜底）
 *   展开成（房间, 轮次）后和各房水位比，每房留前 100 个键。以前是每个水位行各扫一遍 turns，
 *   32 个房间、2 万多条轮次时一次快照要 2 秒；
 * - activity 同步扣除已在原房读过的条目，零额外数据库往返。
 */
export function snapshotRoomReadSql(gate: Frag, withReadState: boolean, withRoomAtCol = true): Frag {
  if (!withReadState) {
    return sql`'[]'::json as room_reads, '{}'::json as room_unread_turns`;
  }
  const butlerExpr: Frag = sql.raw(`coalesce((select butler_key from head), '')`);
  const homeExpr: Frag = effectiveHomeRoomSql(butlerExpr);
  const turnCte: Frag = withRoomAtCol
    ? sql`select u.key, u.topic_key, u.room_at as eff, (${homeExpr}) as home, u.data->'feed_scopes' as fs,
          ${RELAYED_SQL} as relayed, t.key is not null as known, coalesce(t.project_key, '') as tpk,
          coalesce(nullif(t.data->>'kind', ''), 'topic') as tkind, coalesce(t.data->'chat'->>'key', '') as tchat
        from turns u
        left join topics t on t.key = u.topic_key
        where u.role not in ('owner', 'event')
          and u.room_at is not null
          and u.room_at > (select min(read_at) from rr_room)
        union all
        select u.key, u.topic_key, ${EFF_ROOM_AT} as eff, (${homeExpr}) as home, u.data->'feed_scopes' as fs,
          ${RELAYED_SQL} as relayed, t.key is not null as known, coalesce(t.project_key, '') as tpk,
          coalesce(nullif(t.data->>'kind', ''), 'topic') as tkind, coalesce(t.data->'chat'->>'key', '') as tchat
        from turns u
        left join topics t on t.key = u.topic_key
        where u.role not in ('owner', 'event')
          and u.room_at is null
          and ${EFF_ROOM_AT} > (select min(read_at) from rr_room)`
    : sql`select u.key, u.topic_key, ${EFF_ROOM_AT} as eff, (${homeExpr}) as home, u.data->'feed_scopes' as fs,
          ${RELAYED_SQL} as relayed, t.key is not null as known, coalesce(t.project_key, '') as tpk,
          coalesce(nullif(t.data->>'kind', ''), 'topic') as tkind, coalesce(t.data->'chat'->>'key', '') as tchat
        from turns u
        left join topics t on t.key = u.topic_key
        where u.role not in ('owner', 'event')
          and ${EFF_ROOM_AT} > (select min(read_at) from rr_room)`;
  return sql`(select coalesce(json_agg(json_build_array(room_key, turn_key, read_at)), '[]'::json) from room_read_state where ${gate}) as room_reads,
    (select coalesce(json_object_agg(z.rk, z.keys), '{}'::json) from (
      with rr_room as (
        select r.room_key, r.read_at from room_read_state r
        where ${gate} and (r.room_key in ('butler', 'activity')
          or (r.room_key like 'lead:%' and exists (select 1 from projects p where p.key = substring(r.room_key from 6))))
      ), rr_lead_topic as (
        select 'lead:' || p.key as rk, p.data->>'lead_topic_key' as topic_key from projects p
        where coalesce(p.data->>'lead_topic_key', '') <> ''
      ), rr_turn as (
        ${turnCte}
      ), rr_hit as (
        -- 各支互不重叠（有 feed_scopes 的走第一支，旧数据按房间分支），union all 免去整体去重排序；
        -- feed_scopes 里同一房间写了两次也只算一次，否则封顶前 100 个键里会有重复
        select c.key, c.eff, c.home, s.rk
          from rr_turn c
          cross join lateral (
            select distinct x from jsonb_array_elements_text(case when jsonb_typeof(c.fs) = 'array' then c.fs else '[]'::jsonb end) x
          ) s(rk)
        union all
        select c.key, c.eff, c.home, 'butler' from rr_turn c
          where c.fs is null and (c.topic_key = ${butlerExpr} or (c.relayed and c.known and c.tpk = '' and c.tkind = 'topic' and c.tchat = ''))
        union all
        select c.key, c.eff, c.home, lt.rk from rr_turn c join rr_lead_topic lt on lt.topic_key = c.topic_key
          where c.fs is null
        union all
        select c.key, c.eff, c.home, 'lead:' || c.tpk from rr_turn c
          where c.fs is null and c.relayed and c.known and c.tpk <> '' and c.tkind = 'topic'
            and not exists (select 1 from rr_lead_topic lt where lt.topic_key = c.topic_key and lt.rk = 'lead:' || c.tpk)
        union all
        select c.key, c.eff, c.home, 'activity' from rr_turn c
          where c.fs is null and (c.topic_key = ${butlerExpr} or c.relayed or (c.known and c.tkind = 'lead')
            or c.topic_key in (select lt.topic_key from rr_lead_topic lt))
      )
      -- 每房只要前 100 个键（数到 100 封顶，开放问题按键去重），不排序，免得未读很多时整批排一遍
      select h.rk, to_json((array_agg(h.key))[1:${ROOM_UNREAD_CAP}]) as keys
      from rr_hit h
      join rr_room r on r.room_key = h.rk and h.eff > r.read_at
      left join room_read_state hr on h.rk = 'activity' and hr.room_key = h.home
      where h.rk <> 'activity' or h.eff > coalesce(hr.read_at, 0)
      group by h.rk
    ) z) as room_unread_turns`;
}

/** 解析快照单语句带回的 room_reads 数组并汇总最终 room_unread（含开放问题去重与防红点风暴） */
export function parseSnapshotRoomReads(raw: unknown): Record<string, RoomReadMark> {
  const reads: Record<string, RoomReadMark> = {};
  if (!Array.isArray(raw)) return reads;
  for (const row of raw) {
    if (!Array.isArray(row) || row.length < 3) continue;
    const rk: string = str(row[0]);
    if (rk) reads[rk] = { key: str(row[1]), at: num(row[2]) };
  }
  return reads;
}

export function finalizeRoomUnread(
  reads: Record<string, RoomReadMark>,
  rawTurnKeys: unknown,
  projects: UnreadProjectInput[],
  questions: UnreadQuestionInput[],
  topicsByKey: ReadonlyMap<string, UnreadTopicInput>,
): Record<string, number> {
  const unread: Record<string, number> = { butler: 0, activity: 0 };
  for (const p of projects) {
    const rk = `lead:${p.key}`;
    if (p.status === '在做' || rk in reads) unread[rk] = 0;
  }
  for (const rk of Object.keys(reads)) {
    if (rk.startsWith('lead:') && !(rk in unread)) unread[rk] = 0;
  }
  const turnKeysByRoom = new Map<string, Set<string>>();
  const mapObj: Record<string, unknown> = obj(rawTurnKeys);
  for (const rk of Object.keys(reads)) {
    if (!(rk in unread)) continue;
    const rawList = mapObj[rk];
    const keys = new Set<string>(Array.isArray(rawList) ? rawList.map((k: unknown) => str(k)).filter(Boolean) : []);
    turnKeysByRoom.set(rk, keys);
    unread[rk] = Math.min(ROOM_UNREAD_CAP, keys.size);
  }
  for (const q of questions) {
    const topic = topicsByKey.get(q.topic_key);
    if (topic?.isGroup) continue;
    const qRoom: string = topic?.project_key ? `lead:${topic.project_key}` : 'butler';
    const tk: string = str(q.turn_key);
    const homeReadAt: number = reads[qRoom]?.at ?? 0;
    const askedAt: number = q.asked_at ?? 0;
    if (qRoom in reads) {
      const seen = turnKeysByRoom.get(qRoom);
      if (askedAt > homeReadAt && (!tk || !seen?.has(tk))) {
        unread[qRoom] = Math.min(ROOM_UNREAD_CAP, (unread[qRoom] ?? 0) + 1);
      }
    }
    if ('activity' in reads) {
      const actReadAt: number = reads.activity.at;
      const seenAct = turnKeysByRoom.get('activity');
      const unreadInHome: boolean = homeReadAt === 0 || askedAt > homeReadAt;
      if (unreadInHome && askedAt > actReadAt && (!tk || !seenAct?.has(tk))) {
        unread.activity = Math.min(ROOM_UNREAD_CAP, (unread.activity ?? 0) + 1);
      }
    }
  }
  return unread;
}

function parseItem(raw: unknown): RoomReadUpsertItem {
  const o: Record<string, unknown> = obj(raw);
  const roomKey = o.room_key;
  if (typeof roomKey !== 'string' || roomKey.length > 160 || !ROOM_KEY_RE.test(roomKey)) {
    throw new BadRequestException('room_key 不合法');
  }
  const turnKey = o.turn_key;
  if (typeof turnKey !== 'string' || turnKey.length > 160) {
    throw new BadRequestException('turn_key 要是不超过 160 字的字符串');
  }
  const readAt = o.read_at;
  if (typeof readAt !== 'number' || !Number.isFinite(readAt) || readAt < 0 || readAt >= MAX_READ_AT) {
    throw new BadRequestException('read_at 要是合法时间戳（秒）');
  }
  return { room_key: roomKey, turn_key: turnKey, read_at: readAt };
}

/** 校验 PUT /api/room/read 请求体（单条或最多 20 条批量） */
export function parseRoomReadRequest(body: unknown): { batch: boolean; items: RoomReadUpsertItem[] } {
  const o: Record<string, unknown> = obj(body);
  if ('items' in o) {
    if (!Array.isArray(o.items) || !o.items.length || o.items.length > ROOM_READ_BATCH_MAX) {
      throw new BadRequestException(`items 要是 1–${ROOM_READ_BATCH_MAX} 项数组`);
    }
    return { batch: true, items: o.items.map(parseItem) };
  }
  return { batch: false, items: [parseItem(o)] };
}

export interface UnreadProjectInput {
  key: string;
  status: string;
  lead_topic_key: string | null;
}

export interface UnreadQuestionInput {
  topic_key: string;
  turn_key: string | null;
  asked_at: number | null;
}

export interface UnreadTopicInput {
  key: string;
  project_key: string | null;
  kind: string;
  isGroup: boolean;
}

export class RoomReadStore {
  private readonly db: Executes;
  private noTable = false;
  private noRoomAtColumn = false;

  constructor(db: Executes) {
    this.db = db;
  }

  get missing(): boolean {
    return this.noTable;
  }

  markMissing(): void {
    this.noTable = true;
  }

  /** 单调防回退写入单个或多个房间水位；缺表 42P01 时回显请求值不报 500 */
  async upsert(body: unknown): Promise<RoomReadResponse> {
    const { batch, items } = parseRoomReadRequest(body);
    const out: RoomReadItemResponse[] = [];
    for (const item of items) {
      if (this.noTable) {
        out.push({ room_key: item.room_key, turn_key: item.turn_key, read_at: item.read_at });
        continue;
      }
      const runUpsert = (): Promise<unknown> => {
        const maxRoomAt = this.noRoomAtColumn
          ? sql`coalesce((select max((data->>'room_at')::double precision) from turns where jsonb_typeof(data->'room_at') = 'number'), 0)`
          : sql`coalesce((select max(room_at) from turns where room_at is not null), (select max((data->>'room_at')::double precision) from turns where jsonb_typeof(data->'room_at') = 'number'), 0)`;
        return this.db.execute(sql`with lim as (
            select greatest(extract(epoch from now())::double precision + ${READ_AT_FUTURE_SLACK_S},
              ${maxRoomAt}) as cap
          ), up as (
            insert into room_read_state (room_key, turn_key, read_at, _updated_at)
            select ${item.room_key}, case when ${item.read_at}::double precision > lim.cap then '' else ${item.turn_key} end,
              least(${item.read_at}::double precision, lim.cap), current_timestamp
            from lim
            on conflict (room_key) do update
              set turn_key = excluded.turn_key,
                  read_at = excluded.read_at,
                  _updated_at = current_timestamp
              where excluded.read_at > room_read_state.read_at
                 or (excluded.read_at = room_read_state.read_at and excluded.turn_key <> '' and room_read_state.turn_key = '')
                 or room_read_state.read_at > (select cap from lim)
            returning room_key, turn_key, read_at
          )
          select room_key, turn_key, read_at from up
          union all
          select room_key, turn_key, read_at from room_read_state
           where room_key = ${item.room_key} and not exists (select 1 from up)
          limit 1`);
      };
      try {
        // 超过上限的夹到上限（turn_key 跟着清空，它指的那条不在这个时刻）；库里已有的值超过上限（以前写进去的未来水位）时
        // 允许这次写入把它拉回来，否则坏值永远退不回去
        let res: unknown;
        try {
          res = await runUpsert();
        } catch (e: unknown) {
          if (!this.noRoomAtColumn && missingColumn(e)) {
            this.noRoomAtColumn = true;
            res = await runUpsert();
          } else {
            throw e;
          }
        }
        const row = asRows<{ room_key: string; turn_key: string; read_at: number | string }>(res)[0];
        if (row) {
          out.push({ room_key: str(row.room_key), turn_key: str(row.turn_key), read_at: num(row.read_at) });
        } else {
          out.push({ room_key: item.room_key, turn_key: item.turn_key, read_at: item.read_at });
        }
      } catch (e: unknown) {
        if (missingTable(e)) {
          this.noTable = true;
          out.push({ room_key: item.room_key, turn_key: item.turn_key, read_at: item.read_at });
        } else {
          throw e;
        }
      }
    }
    return batch ? { items: out } : out[0];
  }

  /** 读取单个房间水位；无记录或表缺失返回 undefined */
  async readOne(roomKey: string): Promise<RoomReadMark | undefined> {
    if (this.noTable || !ROOM_KEY_RE.test(roomKey)) return undefined;
    try {
      const res = await this.db.execute(
        sql`select turn_key, read_at from room_read_state where room_key = ${roomKey} limit 1`,
      );
      const row = asRows<{ turn_key: string; read_at: number | string }>(res)[0];
      return row ? { key: str(row.turn_key), at: num(row.read_at) } : undefined;
    } catch (e: unknown) {
      if (missingTable(e)) {
        this.noTable = true;
        return undefined;
      }
      throw e;
    }
  }
}
