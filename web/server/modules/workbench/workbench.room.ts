/**
 * 房间时间线查询（GET /api/room，数据约定 v83）：
 * 按 scope 拆为三路独立口径并彻底删除旧 butlerToLeadCte：
 * - scope=butler：纯管家自身 + 独立话题回显（feed_scopes ? 'butler'），绝不查负责人与专项子话题；
 * - scope=lead&project=P：负责人自身（LEAD_ROW，含负责人自己的 via='butler' 经管家转交原话）+ 本专项子话题回显；
 * - scope=activity：全部动态单路查 feed_scopes ? 'activity'（支持 role 过滤与 unread_only 原房已读扣除），
 *   过渡期对无 feed_scopes 的旧行保留兼容兜底（# compat(v83)）。
 * 分页查询合并为单条 CTE SQL，已完成轮次在库内剥离 steps/progress_notes 明细并仅回轻量步骤计数（展开时直查 /api/turns/:key/steps）。
 */
import { sql } from 'drizzle-orm';
import {
  ROOM_LIMIT_MAX,
  type CollabView,
  type OutboxView,
  type RoomReadMark,
  type RoomResponse,
  type RoomRoleFilter,
  type RoomScopeKind,
  type SyncTombstone,
  type TurnView,
} from '@shared/api.interface';
import { collabOf } from '@shared/collab';
import type { Executes } from './workbench.guard';
import { OUT_PAYLOAD } from './workbench.outbox';
import {
  EFF_ROOM_AT,
  INDEPENDENT_TOPIC_KEYS_SQL,
  LEAD_TOPIC_KEYS_SQL,
  RoomReadStore,
  effectiveHomeRoomSql,
} from './workbench.room-read';
import { dedupeRunningTurns, tombstonesOf, turnView, type PageOptions, type TurnRow } from './workbench.snapshot';
import { asRows, jsonRows, missingColumn, missingTable, num, str } from './workbench.util';

/** 大厅与分房响应扩展：补充未过滤真实最大序号 last_seq（及多话题 last_seqs）与常规分页下界 floor */
export interface ServerRoomResponse extends RoomResponse {
  last_seq?: number;
  last_seqs?: Record<string, number>;
  /** 常规分页窗口内最早一条轮次的时刻（秒），不受首屏保底并入的在跑或等用户轮次影响 */
  floor?: number;
}

export interface RoomQueryOptions {
  scope?: RoomScopeKind;
  role?: RoomRoleFilter;
  unreadOnly?: boolean;
}

/** 分页默认条数 */
const ROOM_PAGE = 40;
/** 增量或非分页初读各路条数上限 */
const ROOM_BUTLER = 160;
const ROOM_LEAD = 60;
const ROOM_RELAYED = 80;
const ROOM_ACTIVITY = 160;

/** 发到私聊的话题结论：relayed_at 是数的行（部分索引 idx_turns_relayed 的条件，查询要写成一样的才用得上它） */
const RELAYED = sql.raw(`jsonb_typeof(u.data->'relayed_at') = 'number'`);
const RELAYED_AT = sql.raw(`((u.data->>'relayed_at')::double precision)`);
/** v83 新行：feed_scopes 是数组且 room_at 是数（匹配部分索引 idx_turns_feed_scopes 与 idx_turns_room_at） */
const HAS_FEED_SCOPES = sql.raw(`jsonb_typeof(u.data->'feed_scopes') = 'array'`);
const LEGACY_NO_FEED_SCOPES = sql.raw(`u.data->'feed_scopes' is null`);
const HAS_ROOM_AT = sql.raw(`jsonb_typeof(u.data->'room_at') = 'number'`);
const DIRECT_ROOM_AT = sql.raw(`((u.data->>'room_at')::double precision)`);

/** 大厅与分房返回轮次时在库内裁剪已完成轮次的 steps / progress_notes 大数组，仅留计数供折叠摘要显示；在跑轮保留完整实时步骤 */
const ROOM_TURN_DATA: Frag = sql.raw(`case
  when u.status = 'running' then u.data
  else (u.data - 'steps' - 'progress_notes' - 'total_steps')
    || case
      when (jsonb_typeof(u.data->'steps') = 'array' and jsonb_array_length(u.data->'steps') > 0)
        or (jsonb_typeof(u.data->'total_steps') = 'number' and (u.data->>'total_steps')::int > 0)
      then jsonb_build_object(
        'steps_count', greatest(
          case when jsonb_typeof(u.data->'total_steps') = 'number' then (u.data->>'total_steps')::int else 0 end,
          case when jsonb_typeof(u.data->'steps') = 'array' then jsonb_array_length(u.data->'steps') else 0 end
        ),
        'tool_steps', coalesce((select count(*)::int from jsonb_array_elements(case when jsonb_typeof(u.data->'steps') = 'array' then u.data->'steps' else '[]'::jsonb end) s where coalesce(s->>'kind', '') <> 'think'), 0),
        'think_steps', coalesce((select count(*)::int from jsonb_array_elements(case when jsonb_typeof(u.data->'steps') = 'array' then u.data->'steps' else '[]'::jsonb end) s where coalesce(s->>'kind', '') = 'think'), 0)
      )
      else '{}'::jsonb end
    || case
      when jsonb_typeof(u.data->'progress_notes') = 'array' and jsonb_array_length(u.data->'progress_notes') > 0
      then jsonb_build_object('progress_notes_count', jsonb_array_length(u.data->'progress_notes'))
      else '{}'::jsonb end
end`);

type RoomRow = TurnRow & { topic_key: string; at: string | Date };
type Frag = ReturnType<typeof sql>;

interface LeadScope {
  project: string;
  lead: string;
  topics: string[];
}

const keyList = (keys: string[]): Frag => sql.join(keys.map((k: string) => sql`${k}`), sql`, `);
/** col in (keys)；一个 key 都没有时是 false（`in ()` 不合法） */
const inKeys = (col: Frag, keys: string[]): Frag => (keys.length ? sql`${col} in (${keyList(keys)})` : sql`false`);
const leadScopeKeys = (s: LeadScope): string[] => (s.lead ? [s.lead, ...s.topics] : s.topics);

/** 多路并行的轨号（0 为主轨，1..N 为并行槽位）与轨内顺序号 */
const turnTrack = (a: string): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track') = 'number' then (${a}.data->>'track')::int end, 0)`;
const turnTrackSeq = (a: string): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track_seq') = 'number' then (${a}.data->>'track_seq')::int end, 0)`;

/** 协作的协助方（data.helpers，不是数组时当空） */
const HELPER_KEYS: Frag = sql`jsonb_array_elements_text(case when jsonb_typeof(data->'helpers') = 'array' then data->'helpers' else '[]'::jsonb end) h(k)`;

/** 协作：汇总方或协助方是这几位之一 */
function collabIn(keys: string[]): Frag {
  if (!keys.length) return sql`false`;
  return sql`(integrator in (${keyList(keys)}) or exists (select 1 from ${HELPER_KEYS} where h.k in (${keyList(keys)})))`;
}

/**
 * 某个房间取哪些协作：负责人房是负责人和专项子话题参与的；纯管家房是管家参与的，再加上汇总方、协助方全是管家或直管独立话题的
 * （纯管家页 @ 几个独立话题直接发起的协作，各方的回话本来就在这一页，协作卡和“回复这次协作”要跟着出来）；全部动态不筛
 */
function collabsOfRoom(scopeKind: RoomScopeKind, keys: string[], butler: string | null): Frag | null {
  if (scopeKind === 'lead') return collabIn(keys);
  if (scopeKind !== 'butler') return null;
  const own: string = butler ?? '';
  return sql`(${collabIn(keys)} or (integrator in ${INDEPENDENT_TOPIC_KEYS_SQL}
    and not exists (select 1 from ${HELPER_KEYS} where h.k <> ${own} and h.k not in ${INDEPENDENT_TOPIC_KEYS_SQL})))`;
}

/** 专项页的负责人对话取哪些行：保留普通对话、负责人调度行（wake）和转交管家回执行（handover，兼容旧库未带 handover 字段的已落盘回执）；
 * 仍过滤掉“派出了”“做完了”等内部事件行 */
const LEAD_ROW: Frag = sql.raw(
  `(u.role <> 'event' or coalesce(jsonb_typeof(u.data->'wake'), '') = 'object' or coalesce(jsonb_typeof(u.data->'handover'), '') = 'object' or u.body like '↩ %' or u.body like '⏳ %' or u.body like '↪ %' or u.body like '⚠️ %' or u.body like '⚠ %')`,
);

/** 解析房间 scope，兼容未传 scope 的旧客户端（# compat(v83)） */
function resolveScopeKind(project: string | null, opts: RoomQueryOptions): RoomScopeKind {
  if (opts.scope === 'butler' || opts.scope === 'lead' || opts.scope === 'activity') return opts.scope;
  // # compat(v83): 未传 scope 且带 project → lead；未传 scope 且无 project → activity
  return project ? 'lead' : 'activity';
}

/** 按全部动态的 role 过滤 v83 行的 home_room */
function activityRoleFilter(role: RoomRoleFilter): Frag {
  if (role === 'butler') return sql` and u.data->>'home_room' = 'butler'`;
  if (role === 'lead') return sql` and u.data->>'home_room' like 'lead:%'`;
  if (role === 'topic') return sql` and u.data->>'home_room' like 'topic:%'`;
  return sql``;
}

/** 汇总单句 CTE 返回的 last_seqs 行，保持与旧 readLastSeqs 完全同口径 */
function summarizeLastSeqs(
  scopeKind: RoomScopeKind,
  butler: string | null,
  leadKey: string | null,
  rows: { topic_key: string; max_seq: number | string | null }[],
): { lastSeq?: number; lastSeqs: Record<string, number> } {
  const map: Record<string, number> = {};
  for (const r of rows) {
    const tk: string = str(r.topic_key);
    if (!tk) continue;
    const n: number = typeof r.max_seq === 'number' ? r.max_seq : Number(r.max_seq);
    if (!Number.isInteger(n) || n < 0) continue;
    if (map[tk] === undefined || n > map[tk]) map[tk] = n;
  }
  let lastSeq: number | undefined;
  if (scopeKind === 'lead') {
    if (leadKey && map[leadKey] !== undefined) lastSeq = map[leadKey];
  } else if (butler && map[butler] !== undefined) {
    lastSeq = map[butler];
  } else {
    const vals: number[] = Object.values(map);
    if (vals.length) lastSeq = Math.max(...vals);
  }
  return { ...(lastSeq !== undefined ? { lastSeq } : {}), lastSeqs: map };
}

/** 房间的读：门面类（workbench.query.service.ts）转过来 */
export class RoomReads {
  private readonly db: Executes;
  private readonly readStore: RoomReadStore;
  private noTombstoneTable = false;
  private noCollabTable = false;
  private noVerColumn = false;
  private noRoomAtColumn = false;

  constructor(db: Executes, readStore?: RoomReadStore) {
    this.db = db;
    this.readStore = readStore ?? new RoomReadStore(db);
  }

  async room(
    after: string | null,
    page: PageOptions = {},
    project: string | null = null,
    opts: RoomQueryOptions = {},
  ): Promise<ServerRoomResponse> {
    const scopeKind: RoomScopeKind = resolveScopeKind(project, opts);
    const roleFilter: RoomRoleFilter = opts.role ?? 'all';
    const unreadOnly: boolean = opts.unreadOnly === true;
    const since = after && !Number.isNaN(Date.parse(after)) ? new Date(after).toISOString() : null;
    const roomKey: string = scopeKind === 'lead' && project ? `lead:${project}` : scopeKind;
    const paged: boolean = !since && (
      typeof page.limit === 'number'
      || typeof page.before === 'number'
      || scopeKind === 'lead'
      || scopeKind === 'butler'
      || roleFilter !== 'all'
      || unreadOnly
    );
    if (paged) {
      return this.roomPage(scopeKind, project, roomKey, page, roleFilter, unreadOnly);
    }

    const [butlerRes, leadScope, roomRead] = await Promise.all([
      this.db.execute(sql`select key from topics where data->>'kind' = 'butler' order by updated_at desc limit 1`),
      scopeKind === 'lead' && project ? this.leadScope(project) : Promise.resolve(null),
      this.readStore.readOne(roomKey),
    ]);
    const butler: string | null = asRows<{ key: string }>(butlerRes)[0]?.key ?? null;
    return this.roomDelta(scopeKind, butler, since, leadScope, roleFilter, unreadOnly, roomRead);
  }

  /** 增量拉取（带 after）或全部动态无分页初读（兼容旧调用方） */
  private async roomDelta(
    scopeKind: RoomScopeKind,
    butler: string | null,
    since: string | null,
    leadScope: LeadScope | null,
    roleFilter: RoomRoleFilter,
    unreadOnly: boolean,
    roomRead: RoomReadMark | undefined,
  ): Promise<ServerRoomResponse> {
    const fresh = since ? sql`and (u._updated_at > ${since}::timestamptz or u.status = 'running')` : sql``;
    const keys: string[] = scopeKind === 'lead' && leadScope
      ? leadScopeKeys(leadScope)
      : scopeKind === 'butler' && butler
        ? [butler]
        : [];
    const collabScope: Frag | null = collabsOfRoom(scopeKind, keys, butler);
    const collabWhere: Frag[] = [
      ...(since ? [sql`_updated_at > ${since}::timestamptz`] : []),
      ...(collabScope ? [collabScope] : []),
    ];
    const delWhere: Frag = scopeKind === 'lead' || scopeKind === 'butler'
      ? sql` and ${inKeys(sql`topic_key`, keys)}`
      : sql``;
    const outboxSql = this.outboxWhereSql(scopeKind, butler, leadScope);
    const activityUnreadAt: number = roomRead?.at ?? 0;

    const runQueries = (withVer: boolean): Promise<[unknown, unknown, unknown, unknown, unknown, unknown]> => {
      const cols = withVer
        ? sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, ${ROOM_TURN_DATA} as data, u.ver, u._updated_at as at`
        : sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, ${ROOM_TURN_DATA} as data, u._updated_at as at`;
      const filteredEvSql = this.filteredEventsSql(scopeKind, leadScope, withVer, since);
      return Promise.all([
        this.deltaTurnsQuery(scopeKind, butler, leadScope, roleFilter, unreadOnly, activityUnreadAt, cols, fresh),
        this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
            from outbox where kind = 'say' and (${outboxSql})
            order by seq desc limit 40`),
        this.db.execute(sql`select key, data, _updated_at as at from collabs${collabWhere.length ? sql` where ${sql.join(collabWhere, sql` and `)}` : sql``}
            order by updated_at desc limit 40`)
          .catch((e: unknown) => { if (missingTable(e)) return []; throw e; }),
        since && !this.noTombstoneTable && withVer
          ? this.db.execute(sql`select entity_type as type, entity_key as key, topic_key, ver, deleted_at as at from sync_tombstones
              where entity_type = 'turn' and deleted_at > ${since}::timestamptz${delWhere}
              order by ver desc, entity_key asc limit 200`)
              .catch((e: unknown) => {
                if (missingTable(e)) {
                  this.noTombstoneTable = true;
                  return [];
                }
                if (missingColumn(e)) {
                  this.noVerColumn = true;
                  return [];
                }
                throw e;
              })
          : Promise.resolve([]),
        filteredEvSql ? this.db.execute(filteredEvSql) : Promise.resolve([]),
        this.readLastSeqs(scopeKind, butler, leadScope),
      ]);
    };

    let turnRes: unknown;
    let outRes: unknown;
    let collabRes: unknown;
    let delRes: unknown;
    let filteredRes: unknown;
    let seqRes: unknown;
    try {
      [turnRes, outRes, collabRes, delRes, filteredRes, seqRes] = await runQueries(!this.noVerColumn);
    } catch (e: unknown) {
      if (!this.noVerColumn && missingColumn(e)) {
        this.noVerColumn = true;
        [turnRes, outRes, collabRes, delRes, filteredRes, seqRes] = await runQueries(false);
      } else {
        throw e;
      }
    }
    const { lastSeq, lastSeqs } = seqRes as { lastSeq?: number; lastSeqs: Record<string, number> };
    const rows: RoomRow[] = asRows<RoomRow>(turnRes);
    const { turns, cursor: turnCursor } = this.roomTurns(rows, since);
    let cursor: string | null = turnCursor;
    const collabs: CollabView[] = [];
    for (const r of asRows<{ key: string; data: unknown; at: string | Date }>(collabRes)) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
      const c: CollabView | null = collabOf(r.key, r.data);
      if (c) collabs.push(c);
    }
    const delRows = asRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(delRes);
    for (const r of delRows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
    }
    const filteredRows = asRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(filteredRes);
    for (const r of filteredRows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
    }
    const visibleKeys = new Set<string>(turns.map((t: TurnView) => t.key));
    const deleted: SyncTombstone[] = this.mergeDeleted(tombstonesOf(delRows), tombstonesOf(filteredRows), visibleKeys);
    return {
      butler_key: butler,
      turns,
      outbox: asRows<OutboxView>(outRes),
      cursor,
      ...(collabs.length ? { collabs } : {}),
      ...(deleted.length ? { deleted } : {}),
      ...(lastSeq !== undefined ? { last_seq: lastSeq } : {}),
      ...(Object.keys(lastSeqs).length ? { last_seqs: lastSeqs } : {}),
      room_read: roomRead ?? null,
    };
  }

  private async deltaTurnsQuery(
    scopeKind: RoomScopeKind,
    butler: string | null,
    leadScope: LeadScope | null,
    roleFilter: RoomRoleFilter,
    unreadOnly: boolean,
    activityReadAt: number,
    cols: Frag,
    fresh: Frag,
  ): Promise<RoomRow[]> {
    const parts: Promise<unknown>[] = [];
    if (scopeKind === 'butler') {
      const seqOrder: Frag = sql.raw(`u.seq desc, ${turnTrack('u')} desc, ${turnTrackSeq('u')} desc, u.key desc`);
      if (butler) {
        parts.push(this.db.execute(sql`select ${cols} from turns u where u.topic_key = ${butler} ${fresh}
            order by ${seqOrder} limit ${ROOM_BUTLER}`));
      }
      parts.push(this.db.execute(sql`select ${cols} from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'butler' and u.topic_key <> ${butler ?? ''} ${fresh}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      // # compat(v83): 老无 feed_scopes 的独立话题回带轮次兜底
      parts.push(this.db.execute(sql`select ${cols} from turns u
          where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and u.topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL} ${fresh}
          order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
    } else if (scopeKind === 'lead') {
      if (!leadScope) return [];
      const leadScopeKey = `lead:${leadScope.project}`;
      if (leadScope.lead) {
        parts.push(this.db.execute(sql`select ${cols} from turns u where u.topic_key = ${leadScope.lead} and ${LEAD_ROW} ${fresh}
            order by u.seq desc, u.key desc limit ${ROOM_LEAD}`));
      }
      parts.push(this.db.execute(sql`select ${cols} from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? ${leadScopeKey} and u.topic_key <> ${leadScope.lead} ${fresh}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      // # compat(v83): 老无 feed_scopes 的本专项子话题回带兜底
      if (leadScope.topics.length) {
        parts.push(this.db.execute(sql`select ${cols} from turns u
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and ${inKeys(sql`u.topic_key`, leadScope.topics)} ${fresh}
            order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      }
    } else {
      const roleSql = activityRoleFilter(roleFilter);
      const unreadGuard = this.activityUnreadWhere(unreadOnly, activityReadAt, butler);
      parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity'${roleSql}${unreadGuard.where} ${fresh}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_ACTIVITY}`));
      // # compat(v83): 过渡期对无 feed_scopes 的老行保留兜底支路
      if (roleFilter === 'all' || roleFilter === 'butler') {
        if (butler) {
          parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
              where ${LEGACY_NO_FEED_SCOPES} and u.topic_key = ${butler}${unreadGuard.where} ${fresh}
              order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_BUTLER}`));
        }
      }
      if (roleFilter === 'all' || roleFilter === 'lead') {
        parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
            where ${LEGACY_NO_FEED_SCOPES} and u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role <> 'event'${unreadGuard.where} ${fresh}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_LEAD}`));
      }
      if (roleFilter === 'all' || roleFilter === 'topic') {
        parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED}${unreadGuard.where} ${fresh}
            order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      }
    }
    const results = await Promise.all(parts);
    return results.flatMap((res) => asRows<RoomRow>(res));
  }

  /** 按 scope 过滤 outbox 待发消息 */
  private outboxWhereSql(scopeKind: RoomScopeKind, butler: string | null, leadScope: LeadScope | null): Frag {
    if (scopeKind === 'butler') {
      return sql`payload->>'target_room' = 'butler'
        or (payload->>'target_room' is null and topic_key = ${butler ?? ''})
        or (payload->>'room' = 'true' and coalesce(payload->>'from_activity', '') <> 'true' and topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL})`;
    }
    if (scopeKind === 'lead' && leadScope) {
      const target = `lead:${leadScope.project}`;
      const keys = leadScopeKeys(leadScope);
      return sql`payload->>'target_room' = ${target} or (payload->>'target_room' is null and ${inKeys(sql`topic_key`, keys)})`;
    }
    return sql`payload->>'from_activity' = 'true' or payload->>'room' = 'true'`;
  }

  /** 全部动态 unread_only=1 过滤（排除 owner/event、弱于 activity 水位及原房已读条目） */
  private activityUnreadWhere(unreadOnly: boolean, activityReadAt: number, butler: string | null): { join: Frag; where: Frag } {
    if (!unreadOnly) return { join: sql``, where: sql`` };
    if (this.readStore.missing) {
      return {
        join: sql``,
        where: sql` and u.role not in ('owner', 'event') and ${EFF_ROOM_AT} > ${activityReadAt}`,
      };
    }
    const homeExpr: Frag = effectiveHomeRoomSql(butler);
    return {
      join: sql` left join topics t on t.key = u.topic_key left join room_read_state hr on hr.room_key = (${homeExpr})`,
      where: sql` and u.role not in ('owner', 'event') and ${EFF_ROOM_AT} > ${activityReadAt} and ${EFF_ROOM_AT} > coalesce(hr.read_at, 0)`,
    };
  }

  /** 查询当前范围内未过滤的真实最大序号，保证遇过滤事件时前端水位依然连续推进 */
  private async readLastSeqs(
    scopeKind: RoomScopeKind,
    butler: string | null,
    leadScope: LeadScope | null,
  ): Promise<{ lastSeq?: number; lastSeqs: Record<string, number> }> {
    let turnFilter: Frag;
    let topicFilter: Frag;
    if (scopeKind === 'butler') {
      turnFilter = butler ? sql`topic_key = ${butler}` : sql`false`;
      topicFilter = butler ? sql`key = ${butler}` : sql`false`;
    } else if (scopeKind === 'lead') {
      turnFilter = leadScope?.lead ? sql`topic_key = ${leadScope.lead}` : sql`false`;
      topicFilter = leadScope?.lead ? sql`key = ${leadScope.lead}` : sql`false`;
    } else {
      turnFilter = sql`(topic_key = ${butler ?? ''} or topic_key in ${LEAD_TOPIC_KEYS_SQL})`;
      topicFilter = sql`(key = ${butler ?? ''} or key in ${LEAD_TOPIC_KEYS_SQL})`;
    }
    const [turnRes, topicRes] = await Promise.all([
      this.db.execute(sql`select topic_key, max(seq)::int as max_seq from turns where ${turnFilter} group by topic_key`),
      this.db.execute(sql`select key as topic_key,
          case when jsonb_typeof(data->'last_seq') = 'number' then (data->>'last_seq')::int end as max_seq
        from topics where ${topicFilter}`),
    ]);
    return summarizeLastSeqs(scopeKind, butler, leadScope?.lead ?? null, [
      ...asRows<{ topic_key: string; max_seq: number | string | null }>(turnRes),
      ...asRows<{ topic_key: string; max_seq: number | string | null }>(topicRes),
    ]);
  }

  /** 被时间线过滤掉的事件行：用于推进游标并经 deleted 下发清退信号 */
  private filteredEventsSql(scopeKind: RoomScopeKind, leadScope: LeadScope | null, withVer: boolean, since: string | null): Frag | null {
    if (scopeKind === 'butler') return null;
    const verExpr: Frag = withVer ? sql`u.ver` : sql`0::bigint as ver`;
    const timeWhere: Frag = since
      ? sql` and u._updated_at > ${since}::timestamptz`
      : sql` and u._updated_at > now() - interval '24 hours'`;
    if (scopeKind === 'lead') {
      if (!leadScope?.lead) return null;
      return sql`select 'turn'::text as type, u.key, u.topic_key, ${verExpr}, u._updated_at as at from turns u
        where u.topic_key = ${leadScope.lead} and not coalesce(${LEAD_ROW}, false)${timeWhere}
        order by u._updated_at desc, u.key asc limit 200`;
    }
    return sql`select 'turn'::text as type, u.key, u.topic_key, ${verExpr}, u._updated_at as at from turns u
      where u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role = 'event'${timeWhere}
      order by u._updated_at desc, u.key asc limit 200`;
  }

  /** 合并显式删除墓碑与过滤事件清退信号，跳过本次可见返回键并按 key 保留较大 ver */
  private mergeDeleted(existing: SyncTombstone[], extra: SyncTombstone[], visibleKeys: ReadonlySet<string>): SyncTombstone[] {
    const byKey = new Map<string, SyncTombstone>();
    for (const d of [...existing, ...extra]) {
      if (visibleKeys.has(d.key)) continue;
      const prev: SyncTombstone | undefined = byKey.get(d.key);
      if (!prev || d.ver >= prev.ver) byKey.set(d.key, d);
    }
    return [...byKey.values()];
  }

  /** 行 → TurnView（带 topic_key），按 key 去重并做单活去重；cursor 是这些行里最晚的 _updated_at */
  private roomTurns(rows: RoomRow[], start: string | null): { turns: TurnView[]; cursor: string | null } {
    let cursor: string | null = start;
    const seen = new Set<string>();
    const turns: (TurnView & { topic_key: string })[] = [];
    for (const r of rows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
      if (seen.has(r.key)) continue;
      seen.add(r.key);
      turns.push({ ...turnView(r), topic_key: r.topic_key });
    }
    return { turns: dedupeRunningTurns(turns), cursor };
  }

  /**
   * 单条 CTE 拼出分房分页查询：一次往返内完成元信息（butler/leadScope/room_read）、候选排序与边界去重、
   * 首屏在跑保底并入、已完成轮次步骤裁剪、outbox、collabs、墓碑、过滤事件与 last_seqs。
   * 仅当整页全部轮次恰好同秒卡死在边界时刻时才触发第 2 条同秒兜底查询。
   */
  private async roomPage(
    scopeKind: RoomScopeKind,
    project: string | null,
    roomKey: string,
    page: PageOptions,
    roleFilter: RoomRoleFilter,
    unreadOnly: boolean,
  ): Promise<ServerRoomResponse> {
    const n: number = Math.min(Math.max(Math.floor(page.limit ?? ROOM_PAGE), 1), ROOM_LIMIT_MAX);
    const before: number | null = typeof page.before === 'number' && Number.isFinite(page.before) && page.before >= 0 && page.before < 1e11 ? page.before : null;
    if (scopeKind === 'lead' && !project) {
      return { butler_key: null, turns: [], outbox: [], cursor: null, room_read: null, has_more: false };
    }

    const butlerExpr: Frag = sql.raw(`coalesce((select butler_key from meta), '')`);
    const leadExpr: Frag = sql.raw(`coalesce((select lead_key from meta), '')`);
    const readAtExpr: Frag = sql.raw(`coalesce((select read_at from meta), 0)`);

    const buildCandsUnion = (
      withReadState: boolean,
      withRoomAt: boolean,
      cap: number,
      edgeEq: number | null,
    ): Frag => {
      const effExpr: Frag = withRoomAt ? sql`coalesce(u.room_at, ${EFF_ROOM_AT})` : EFF_ROOM_AT;
      const olderEff: Frag = before === null ? sql`` : sql` and ${effExpr} < ${before}`;
      const olderNative: Frag = before === null ? sql`` : sql` and u.room_at < ${before}`;
      const olderDirect: Frag = before === null ? sql`` : sql` and ${DIRECT_ROOM_AT} < ${before}`;
      const olderRelayed: Frag = before === null ? sql`` : sql` and ${RELAYED_AT} < ${before}`;
      const eqEff: Frag = edgeEq === null ? sql`` : sql` and ${effExpr} = ${edgeEq}`;
      const eqNative: Frag = edgeEq === null ? sql`` : sql` and u.room_at = ${edgeEq}`;
      const eqDirect: Frag = edgeEq === null ? sql`` : sql` and ${DIRECT_ROOM_AT} = ${edgeEq}`;
      const eqRelayed: Frag = edgeEq === null ? sql`` : sql` and ${RELAYED_AT} = ${edgeEq}`;
      const parts: Frag[] = [];
      if (scopeKind === 'butler') {
        parts.push(sql`(select u.key, ${effExpr} as room_at from turns u
          where ${butlerExpr} <> '' and u.topic_key = ${butlerExpr}${olderEff}${eqEff}
          order by ${effExpr} desc, u.key desc limit ${cap})`);
        parts.push(sql`(select u.key, ${effExpr} as room_at from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'butler' and u.topic_key <> ${butlerExpr}${olderEff}${eqEff}
          order by ${effExpr} desc, u.key desc limit ${cap})`);
        // # compat(v83): 老无 feed_scopes 的独立私聊话题回带兜底
        parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u
          where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and u.topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL}${olderRelayed}${eqRelayed}
          order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
      } else if (scopeKind === 'lead') {
        const leadScopeKey = `lead:${project}`;
        parts.push(sql`(select u.key, ${effExpr} as room_at from turns u
          where ${leadExpr} <> '' and u.topic_key = ${leadExpr} and ${LEAD_ROW}${olderEff}${eqEff}
          order by ${effExpr} desc, u.key desc limit ${cap})`);
        parts.push(sql`(select u.key, ${effExpr} as room_at from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? ${leadScopeKey} and u.topic_key <> ${leadExpr}${olderEff}${eqEff}
          order by ${effExpr} desc, u.key desc limit ${cap})`);
        // # compat(v83): 老无 feed_scopes 的本专项子话题回带兜底
        parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u
          where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and u.topic_key in (select key from lead_topic_set)${olderRelayed}${eqRelayed}
          order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
      } else {
        const roleSql = activityRoleFilter(roleFilter);
        const homeExpr: Frag = effectiveHomeRoomSql(butlerExpr);
        const unreadJoin: Frag = !unreadOnly
          ? sql``
          : withReadState
            ? sql` left join topics t on t.key = u.topic_key left join room_read_state hr on hr.room_key = (${homeExpr})`
            : sql``;
        const unreadWhere = (atExpr: Frag): Frag => {
          if (!unreadOnly) return sql``;
          return withReadState
            ? sql` and u.role not in ('owner', 'event') and ${atExpr} > ${readAtExpr} and ${atExpr} > coalesce(hr.read_at, 0)`
            : sql` and u.role not in ('owner', 'event') and ${atExpr} > ${readAtExpr}`;
        };
        if (withRoomAt) {
          // 主路命中 idx_turns_feed_scopes + idx_turns_room_at_col
          parts.push(sql`(select u.key, u.room_at as room_at from turns u${unreadJoin}
            where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity' and u.room_at is not null${roleSql}${unreadWhere(sql`u.room_at`)}${olderNative}${eqNative}
            order by u.room_at desc, u.key desc limit ${cap})`);
          parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u${unreadJoin}
            where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity' and u.room_at is null${roleSql}${unreadWhere(EFF_ROOM_AT)}${olderEff}${eqEff}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        } else {
          parts.push(sql`(select u.key, ${DIRECT_ROOM_AT} as room_at from turns u${unreadJoin}
            where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity' and ${HAS_ROOM_AT}${roleSql}${unreadWhere(DIRECT_ROOM_AT)}${olderDirect}${eqDirect}
            order by ${DIRECT_ROOM_AT} desc, u.key desc limit ${cap})`);
          parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u${unreadJoin}
            where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity' and not coalesce(${HAS_ROOM_AT}, false)${roleSql}${unreadWhere(EFF_ROOM_AT)}${olderEff}${eqEff}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        }
        if (roleFilter === 'all' || roleFilter === 'butler') {
          parts.push(sql`(select u.key, ${effExpr} as room_at from turns u${unreadJoin}
            where ${LEGACY_NO_FEED_SCOPES} and ${butlerExpr} <> '' and u.topic_key = ${butlerExpr}${unreadWhere(effExpr)}${olderEff}${eqEff}
            order by ${effExpr} desc, u.key desc limit ${cap})`);
        }
        if (roleFilter === 'all' || roleFilter === 'lead') {
          parts.push(sql`(select u.key, ${effExpr} as room_at from turns u${unreadJoin}
            where ${LEGACY_NO_FEED_SCOPES} and u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role <> 'event'${unreadWhere(effExpr)}${olderEff}${eqEff}
            order by ${effExpr} desc, u.key desc limit ${cap})`);
        }
        if (roleFilter === 'all' || roleFilter === 'topic') {
          parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u${unreadJoin}
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED}${unreadWhere(RELAYED_AT)}${olderRelayed}${eqRelayed}
            order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
        }
      }
      return sql.join(parts, sql` union all `);
    };

    const buildMetaCte = (withReadState: boolean): Frag => sql`meta as (
      select
        (select key from topics where data->>'kind' = 'butler' order by updated_at desc limit 1) as butler_key,
        ${scopeKind === 'lead' && project
          ? sql`(select p.data->>'lead_topic_key' from projects p where p.key = ${project} limit 1)`
          : sql`null::text`} as lead_key,
        ${withReadState ? sql`(select turn_key from room_read_state where room_key = ${roomKey} limit 1)` : sql`null::text`} as read_turn_key,
        ${withReadState ? sql`(select read_at from room_read_state where room_key = ${roomKey} limit 1)` : sql`null::double precision`} as read_at
    ),
    lead_topic_set as (
      ${scopeKind === 'lead' && project
        ? sql`select t.key from topics t where t.project_key = ${project} and coalesce(t.data->>'kind', '') not in ('butler', 'lead')`
        : sql`select null::text as key where false`}
    )`;

    const liveKeysSql = (): Frag => {
      if (before !== null || unreadOnly) {
        return sql`select null::text as key, 0::bigint as lrn where false`;
      }
      if (scopeKind === 'butler') {
        return sql`select u.key, row_number() over (order by u.seq desc, u.key desc) as lrn from turns u
          where ${butlerExpr} <> '' and u.topic_key = ${butlerExpr} and u.role <> 'event' and u.status in ('running', 'waiting')
          order by u.seq desc, u.key desc limit 20`;
      }
      if (scopeKind === 'lead') {
        return sql`select u.key, row_number() over (order by u.seq desc, u.key desc) as lrn from turns u
          where ${leadExpr} <> '' and u.topic_key = ${leadExpr} and u.role <> 'event' and u.status in ('running', 'waiting')
          order by u.seq desc, u.key desc limit 20`;
      }
      if (roleFilter === 'topic') {
        return sql`select null::text as key, 0::bigint as lrn where false`;
      }
      const liveFilter: Frag = roleFilter === 'butler'
        ? sql`(${butlerExpr} <> '' and u.topic_key = ${butlerExpr})`
        : roleFilter === 'lead'
          ? sql`u.topic_key in ${LEAD_TOPIC_KEYS_SQL}`
          : sql`((${butlerExpr} <> '' and u.topic_key = ${butlerExpr}) or u.topic_key in ${LEAD_TOPIC_KEYS_SQL})`;
      return sql`select u.key, row_number() over (order by u.seq desc, u.key desc) as lrn from turns u
        where ${liveFilter} and u.role <> 'event' and u.status in ('running', 'waiting')
        order by u.seq desc, u.key desc limit 40`;
    };

    const outOlder = before === null ? sql`` : sql` and _created_at < to_timestamp(${before})`;
    const outboxWhere: Frag = scopeKind === 'butler'
      ? sql`payload->>'target_room' = 'butler'
          or (payload->>'target_room' is null and ${butlerExpr} <> '' and topic_key = ${butlerExpr})
          or (payload->>'room' = 'true' and coalesce(payload->>'from_activity', '') <> 'true' and topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL})`
      : scopeKind === 'lead'
        ? sql`payload->>'target_room' = ${`lead:${project}`}
            or (payload->>'target_room' is null and ((${leadExpr} <> '' and topic_key = ${leadExpr}) or topic_key in (select key from lead_topic_set)))`
        : sql`payload->>'from_activity' = 'true' or payload->>'room' = 'true'`;

    const collabWhere: Frag = scopeKind === 'butler'
      ? sql` where ((${butlerExpr} <> '' and (integrator = ${butlerExpr} or exists (select 1 from ${HELPER_KEYS} where h.k = ${butlerExpr})))
          or (integrator in ${INDEPENDENT_TOPIC_KEYS_SQL}
            and not exists (select 1 from ${HELPER_KEYS} where h.k <> ${butlerExpr} and h.k not in ${INDEPENDENT_TOPIC_KEYS_SQL})))`
      : scopeKind === 'lead'
        ? sql` where ((${leadExpr} <> '' and integrator = ${leadExpr}) or integrator in (select key from lead_topic_set)
            or exists (select 1 from ${HELPER_KEYS} where (${leadExpr} <> '' and h.k = ${leadExpr}) or h.k in (select key from lead_topic_set)))`
        : sql``;

    const delWhere: Frag = scopeKind === 'butler'
      ? sql` and ${butlerExpr} <> '' and topic_key = ${butlerExpr}`
      : scopeKind === 'lead'
        ? sql` and ((${leadExpr} <> '' and topic_key = ${leadExpr}) or topic_key in (select key from lead_topic_set))`
        : sql``;

    const lastSeqTurnFilter: Frag = scopeKind === 'butler'
      ? sql`${butlerExpr} <> '' and topic_key = ${butlerExpr}`
      : scopeKind === 'lead'
        ? sql`${leadExpr} <> '' and topic_key = ${leadExpr}`
        : sql`((${butlerExpr} <> '' and topic_key = ${butlerExpr}) or topic_key in ${LEAD_TOPIC_KEYS_SQL})`;

    const lastSeqTopicFilter: Frag = scopeKind === 'butler'
      ? sql`${butlerExpr} <> '' and key = ${butlerExpr}`
      : scopeKind === 'lead'
        ? sql`${leadExpr} <> '' and key = ${leadExpr}`
        : sql`((${butlerExpr} <> '' and key = ${butlerExpr}) or key in ${LEAD_TOPIC_KEYS_SQL})`;

    const runSingleCte = (
      withVer: boolean,
      withReadState: boolean,
      withCollabs: boolean,
      withTombstones: boolean,
      withRoomAt: boolean,
    ): Promise<unknown> => {
      const verCol = withVer ? sql`, u.ver` : sql``;
      const collabsCol = before === null && withCollabs
        ? sql`(select coalesce(json_agg(cl order by cl.updated_at desc), '[]'::json) from (
            select key, data, updated_at, _updated_at as at from collabs${collabWhere}
            order by updated_at desc limit 40) cl)`
        : sql`'[]'::json`;
      const delCol = before === null && withTombstones && withVer
        ? sql`(select coalesce(json_agg(dl order by dl.ver desc, dl.key asc), '[]'::json) from (
            select entity_type as type, entity_key as key, topic_key, ver, deleted_at as at from sync_tombstones
            where entity_type = 'turn' and deleted_at > now() - interval '24 hours'${delWhere}
            order by ver desc, entity_key asc limit 200) dl)`
        : sql`'[]'::json`;
      const filteredCol = before !== null || scopeKind === 'butler'
        ? sql`'[]'::json`
        : scopeKind === 'lead'
          ? sql`(select coalesce(json_agg(fe order by fe.at desc, fe.key asc), '[]'::json) from (
              select 'turn'::text as type, u.key, u.topic_key, ${withVer ? sql`u.ver` : sql`0::bigint as ver`}, u._updated_at as at from turns u
              where ${leadExpr} <> '' and u.topic_key = ${leadExpr} and not coalesce(${LEAD_ROW}, false) and u._updated_at > now() - interval '24 hours'
              order by u._updated_at desc, u.key asc limit 200) fe)`
          : sql`(select coalesce(json_agg(fe order by fe.at desc, fe.key asc), '[]'::json) from (
              select 'turn'::text as type, u.key, u.topic_key, ${withVer ? sql`u.ver` : sql`0::bigint as ver`}, u._updated_at as at from turns u
              where u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role = 'event' and u._updated_at > now() - interval '24 hours'
              order by u._updated_at desc, u.key asc limit 200) fe)`;
      const seqsCol = before === null
        ? sql`(select coalesce(json_agg(s), '[]'::json) from (
            select topic_key, max(seq)::int as max_seq from turns where ${lastSeqTurnFilter} group by topic_key
            union all
            select key as topic_key, (data->>'last_seq')::int as max_seq from topics
            where ${lastSeqTopicFilter} and jsonb_typeof(data->'last_seq') = 'number'
          ) s)`
        : sql`'[]'::json`;

      return this.db.execute(sql`with
        ${buildMetaCte(withReadState)},
        cands_raw as (
          ${buildCandsUnion(withReadState, withRoomAt, n + 1, null)}
        ),
        cands_dedup as (
          select key, max(room_at) as room_at from cands_raw group by key
        ),
        cands_ranked as (
          select key, room_at, row_number() over (order by room_at desc, key desc) as rn from cands_dedup
        ),
        cands_meta as (
          select
            exists (select 1 from cands_ranked where rn > ${n}) as has_more,
            (select room_at from cands_ranked where rn = ${n + 1}) as edge_at,
            (select room_at from cands_ranked where rn = ${n}) as last_at
        ),
        page_cands as (
          select r.key, r.room_at, r.rn
          from cands_ranked r, cands_meta m
          where r.rn <= ${n}
            and not (m.has_more and m.last_at = m.edge_at and r.room_at = m.edge_at)
        ),
        tie_all as (
          select (m.has_more and m.last_at = m.edge_at and not exists (select 1 from page_cands)) as needed,
            m.edge_at as edge_at
          from cands_meta m
        ),
        live_keys as (
          ${liveKeysSql()}
        ),
        take_keys as (
          select key, rn as ord from page_cands
          union all
          select l.key, 1000000 + l.lrn as ord
          from live_keys l
          where not exists (select 1 from page_cands p where p.key = l.key)
        )
        select
          (select butler_key from meta) as butler_key,
          (select lead_key from meta) as lead_key,
          (select read_turn_key from meta) as read_turn_key,
          (select read_at from meta) as read_at,
          (select has_more from cands_meta) as has_more,
          (select needed from tie_all) as tie_needed,
          (select edge_at from tie_all) as tie_edge_at,
          (select min(room_at) from page_cands where room_at > 0) as page_floor,
          (select coalesce(json_agg(x order by x.ord asc), '[]'::json) from (
            select tk.ord, u.topic_key, u.key, u.seq, u.role, u.status, u.body, ${ROOM_TURN_DATA} as data${verCol}, u._updated_at as at
            from take_keys tk join turns u on u.key = tk.key
          ) x) as turns,
          (select coalesce(json_agg(o order by o.seq desc), '[]'::json) from (
            select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
            from outbox where kind = 'say' and (${outboxWhere})${outOlder}
            order by seq desc limit ${before === null ? 40 : n}
          ) o) as outbox,
          ${collabsCol} as collabs,
          ${delCol} as deleted,
          ${filteredCol} as filtered,
          ${seqsCol} as last_seqs`);
    };

    let res: unknown;
    for (let attempt = 0; ; attempt += 1) {
      try {
        res = await runSingleCte(!this.noVerColumn, !this.readStore.missing, !this.noCollabTable, !this.noTombstoneTable, !this.noRoomAtColumn);
        break;
      } catch (e: unknown) {
        const msg = `${String((e as { message?: unknown })?.message ?? '')} ${String((e as { cause?: { message?: unknown } })?.cause?.message ?? '')}`;
        if (attempt < 6 && missingTable(e)) {
          if (!this.readStore.missing && msg.includes('room_read_state')) {
            this.readStore.markMissing();
            continue;
          }
          if (!this.noCollabTable && msg.includes('collabs')) {
            this.noCollabTable = true;
            continue;
          }
          if (!this.noTombstoneTable && msg.includes('sync_tombstones')) {
            this.noTombstoneTable = true;
            continue;
          }
          if (!this.readStore.missing) {
            this.readStore.markMissing();
            continue;
          }
          if (!this.noCollabTable) {
            this.noCollabTable = true;
            continue;
          }
          if (!this.noTombstoneTable) {
            this.noTombstoneTable = true;
            continue;
          }
        }
        if (attempt < 6 && missingColumn(e)) {
          if (msg.includes('room_at') && !this.noRoomAtColumn) {
            this.noRoomAtColumn = true;
            continue;
          }
          if (!this.noVerColumn) {
            this.noVerColumn = true;
            continue;
          }
          if (!this.noRoomAtColumn) {
            this.noRoomAtColumn = true;
            continue;
          }
        }
        throw e;
      }
    }

    const row = asRows<{
      butler_key: string | null;
      lead_key: string | null;
      read_turn_key: string | null;
      read_at: number | string | null;
      has_more: boolean;
      tie_needed: boolean;
      tie_edge_at: number | string | null;
      page_floor: number | string | null;
      turns: unknown;
      outbox: unknown;
      collabs: unknown;
      deleted: unknown;
      filtered: unknown;
      last_seqs: unknown;
    }>(res)[0];

    const butler: string | null = row?.butler_key || null;
    const leadKey: string | null = row?.lead_key || null;
    const roomRead: RoomReadMark | null = !this.readStore.missing && row?.read_at !== null && row?.read_at !== undefined
      ? { key: str(row.read_turn_key), at: num(row.read_at) }
      : null;
    const hasMore: boolean = row?.has_more === true;
    let pageFloor: number | undefined = row?.page_floor !== null && row?.page_floor !== undefined && Number(row.page_floor) > 0
      ? Number(row.page_floor)
      : undefined;
    let rows: RoomRow[] = jsonRows<RoomRow>(row?.turns);

    // 整页所有候选恰好落入同一秒边界时，补跑 1 条同秒兜底查询把该秒全部取出，防分页卡死
    if (row?.tie_needed === true && row.tie_edge_at !== null && row.tie_edge_at !== undefined) {
      const edge: number = Number(row.tie_edge_at) || 0;
      const verCol = !this.noVerColumn ? sql`, u.ver` : sql``;
      const tieRes = await this.db.execute(sql`with
        ${buildMetaCte(!this.readStore.missing)},
        cands_raw as (
          ${buildCandsUnion(!this.readStore.missing, !this.noRoomAtColumn, ROOM_LIMIT_MAX * 2, edge)}
        ),
        cands_dedup as (
          select key, max(room_at) as room_at from cands_raw group by key
        ),
        page_cands as (
          select key, room_at, row_number() over (order by room_at desc, key desc) as rn from cands_dedup
        ),
        live_keys as (
          ${liveKeysSql()}
        ),
        take_keys as (
          select key, rn as ord from page_cands
          union all
          select l.key, 1000000 + l.lrn as ord
          from live_keys l
          where not exists (select 1 from page_cands p where p.key = l.key)
        )
        select
          (select min(room_at) from page_cands where room_at > 0) as page_floor,
          (select coalesce(json_agg(x order by x.ord asc), '[]'::json) from (
            select tk.ord, u.topic_key, u.key, u.seq, u.role, u.status, u.body, ${ROOM_TURN_DATA} as data${verCol}, u._updated_at as at
            from take_keys tk join turns u on u.key = tk.key
          ) x) as turns`);
      const tieRow = asRows<{ page_floor: number | string | null; turns: unknown }>(tieRes)[0];
      rows = jsonRows<RoomRow>(tieRow?.turns);
      pageFloor = tieRow?.page_floor !== null && tieRow?.page_floor !== undefined && Number(tieRow.page_floor) > 0
        ? Number(tieRow.page_floor)
        : (edge > 0 ? edge : undefined);
    }

    const { turns, cursor: turnCursor } = this.roomTurns(rows, null);
    let cursor: string | null = before === null ? turnCursor : null;
    const collabs: CollabView[] = [];
    for (const r of jsonRows<{ key: string; data: unknown; at: string | Date }>(row?.collabs)) {
      const at: string = new Date(r.at).toISOString();
      if (before === null && (!cursor || at > cursor)) cursor = at;
      const c: CollabView | null = collabOf(r.key, r.data);
      if (c) collabs.push(c);
    }
    let deleted: SyncTombstone[] = [];
    if (before === null) {
      const delRows = jsonRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(row?.deleted);
      const filteredRows = jsonRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(row?.filtered);
      for (const r of [...delRows, ...filteredRows]) {
        const at: string = new Date(r.at).toISOString();
        if (!cursor || at > cursor) cursor = at;
      }
      const visibleKeys = new Set<string>(turns.map((t: TurnView) => t.key));
      deleted = this.mergeDeleted(tombstonesOf(delRows), tombstonesOf(filteredRows), visibleKeys);
    }
    const { lastSeq, lastSeqs } = before === null
      ? summarizeLastSeqs(scopeKind, butler, leadKey, jsonRows<{ topic_key: string; max_seq: number | string | null }>(row?.last_seqs))
      : { lastSeq: undefined, lastSeqs: {} as Record<string, number> };

    return {
      butler_key: butler,
      turns,
      outbox: jsonRows<OutboxView>(row?.outbox),
      cursor,
      ...(collabs.length ? { collabs } : {}),
      ...(deleted.length ? { deleted } : {}),
      ...(before === null && lastSeq !== undefined ? { last_seq: lastSeq } : {}),
      ...(before === null && Object.keys(lastSeqs).length ? { last_seqs: lastSeqs } : {}),
      ...(pageFloor !== undefined ? { floor: pageFloor } : {}),
      room_read: roomRead,
      has_more: hasMore,
    };
  }

  /** 专项负责人对话范围：负责人主话题与本专项成员话题（供增量拉取的旧无 feed_scopes 回带兜底与协作/发件箱过滤） */
  private async leadScope(project: string): Promise<LeadScope> {
    const row = asRows<{ lead: string | null; topics: unknown }>(await this.db.execute(sql`select
        (select p.data->>'lead_topic_key' from projects p where p.key = ${project} limit 1) as lead,
        (select json_agg(t.key) from topics t where t.project_key = ${project}
          and coalesce(t.data->>'kind', '') not in ('butler', 'lead')) as topics`))[0];
    return {
      project,
      lead: str(row?.lead),
      topics: jsonRows<unknown>(row?.topics).filter((k: unknown): k is string => typeof k === 'string' && k !== ''),
    };
  }
}
