import { Injectable, Inject, BadRequestException, HttpException, Logger } from '@nestjs/common';
import type { Executes } from './workbench.guard';
import { WB_DB } from './workbench.tokens';
import { sql } from 'drizzle-orm';
import {
  ACK_DATA_MAX_BYTES,
  ARTIFACT_TEXT_MAX_BYTES,
  ACK_ITEMS_MAX,
  ACK_ITEMS_MAX_BYTES,
  isSettingsKey,
  isSyncType,
  PLUGIN_READ_ACTIONS,
  type AckResult,
  type InboxResponse,
  type SyncAckRequest,
  type SyncAckResponse,
  type SyncDeleted,
  type SyncItem,
  type SyncRef,
  type SyncType,
  type SyncUpsertRequest,
  type SyncUpsertResponse,
} from '@shared/api.interface';
import { arr, asRows, clipBody, lastOfEach, missingColumn, missingTable, nodeStateName, num, obj, str, touchesSnapshot, verOf } from './workbench.util';
import { backfillTurnsRoomAt, turnRoomAtOf } from './workbench.room-read';
import { backfillTopicsLatestSummary } from './workbench.snapshot';
import { artifactFetchResultOf, imAssistResultOf, stepsFetchResultOf, windowStepsPayload } from './workbench.shapes';
import { ON_DEMAND_KINDS_SQL } from './workbench.outbox';
import { readRev } from './workbench.rev';
import { wake, waitForResult } from './workbench.wake';

const MAX_ITEMS = 500;
/** 主节点之外的机器只收它自己的话题、轮次、问题，以及设置快照和要你处理（存成 settings@<机器>、asks@<机器>） */
const NODE_SETTINGS: readonly string[] = ['settings', 'asks'];
/** 一批里同时写几条（逐条写时）：库查询过闸门（workbench.guard.ts，Covey 这边最多 2 条连接），多发也只是排队，所以 4 条一组就够 */
const CHUNK = 4;
/** 挂着等取件时多久查一次库（毫秒） */
const INBOX_STEP_MS = 200;
/** K1（T1082）：推来的一批什么都没写进库（rev 都没变）时，last_sync（页面上的 synced_at）最多多久刷新一次。页面 3 分钟没同步才提示 */
export const SYNCED_EMPTY_MS = 30_000;
/** v70/v80：过期按需回包缓存（payload._data）的异步清理节流间隔（毫秒） */
const STEPS_DATA_CLEAN_MS = 5 * 60_000;
/** 只读发件（只读 plugin_op、im_assist）的旧行多久删一次、一次最多删几行 */
const READ_OUTBOX_CLEAN_MS = 5 * 60_000;
const READ_OUTBOX_CLEAN_BATCH = 2000;
/** 回执带的 data 要先按页面收的样子核一遍的发件：产物内容（v88）和聊天区 AI 辅助的结果（v93） */
const CHECKED_DATA_KINDS: readonly string[] = ['artifact_fetch', 'im_assist'];
/** v80：敏感插件回包（auth_* / secret_set 的 payload._data）60 秒强擦节流间隔（毫秒） */
const PLUGIN_SENSITIVE_CLEAN_MS = 15_000;
/** v76：删除墓碑表过期清理节流间隔（毫秒）与保留天数 */
const TOMBSTONE_CLEAN_MS = 10 * 60_000;
export const TOMBSTONE_KEEP_DAYS = 7;
/** v82：过期已回执 note_op:save 发件行清理节流间隔（毫秒） */
const NOTE_SAVE_OUTBOX_CLEAN_MS = 10 * 60_000;
/** 历史 turns.room_at 与 topics.latest_summary 懒回填节流间隔（毫秒） */
const BACKFILL_STEP_MS = 2_000;
/** 整批写的类型和先后：话题先于轮次（话题的 last_seq 先删掉推丢了的旧轮次，再写新的轮次） */
const BATCH_ORDER: SyncType[] = ['project', 'topic', 'turn', 'question', 'collab'];

interface WrittenRow {
  key: string;
  ver: number;
}
interface TombstoneRow {
  entity_type: string;
  entity_key: string;
  topic_key: string | null;
  ver: number;
}

const STEPS_FETCH_MAX_ACK = 3000;

function turnJobId(d: Record<string, unknown>): string {
  if (typeof d.job_id === 'number' && Number.isInteger(d.job_id) && d.job_id > 0) return String(d.job_id);
  return str(d.job_id).trim();
}

function turnTrackNum(d: Record<string, unknown>): number {
  return typeof d.track === 'number' && Number.isInteger(d.track) && d.track > 0 ? d.track : 0;
}

/** 同一批次里同一话题（同轨）若出现多条非事件在跑轮，仅保留最新一条落库 */
function dedupeRunningBatch(list: SyncItem[]): SyncItem[] {
  const winners = new Map<string, SyncItem>();
  const newer = (cand: SyncItem, prev: SyncItem): boolean => {
    const cv: number = verOf(cand.ver);
    const pv: number = verOf(prev.ver);
    if (cv > 0 && pv > 0 && cv !== pv) return cv > pv;
    const cs: number = num(obj(cand.data).seq);
    const ps: number = num(obj(prev.data).seq);
    if (cs !== ps) return cs > ps;
    return cand.key > prev.key;
  };
  for (const it of list) {
    const d: Record<string, unknown> = obj(it.data);
    const topicKey: string = str(d.topic_key);
    if (!topicKey || str(d.role, 'agent') === 'event' || str(d.status, 'done') !== 'running') continue;
    const gk = `${topicKey}::${turnTrackNum(d)}`;
    const prev: SyncItem | undefined = winners.get(gk);
    if (!prev || newer(it, prev)) winners.set(gk, it);
  }
  if (!winners.size) return list;
  const keep = new Set<string>(Array.from(winners.values()).map((it: SyncItem) => it.key));
  return list.filter((it: SyncItem) => {
    const d: Record<string, unknown> = obj(it.data);
    if (!str(d.topic_key) || str(d.role, 'agent') === 'event' || str(d.status, 'done') !== 'running') return true;
    return keep.has(it.key);
  });
}

/** 按字符串绑定并显式转成 PostgreSQL bigint，避免超过 32 位 int4 的真实毫秒级 ver 触发参数溢出 */
const sqlBigInt = (n: number): ReturnType<typeof sql> => sql`${String(verOf(n))}::bigint`;

/** 每条要有合法的 type 和 key（settings 的 key 也要合法）；不合法抛 400 */
function checkItems(items: SyncItem[]): void {
  for (const it of items) {
    if (!isSyncType(str(it?.type)) || !str(it?.key)) {
      throw new BadRequestException('每条要有合法的 type 和 key');
    }
    if (it.type === 'settings' && !isSettingsKey(it.key)) throw new BadRequestException('settings 的 key 不合法（设置键、memory:* 或 plugin:* 键）');
  }
}

interface OutboxRow {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

/** 写了一组条目：n 是写进库的条数（rev 没变跳过的不算），snap 是快照有没有变（含话题 last_seq 删掉的旧轮次） */
interface Wrote {
  n: number;
  snap: boolean;
}

/** Covey 一侧（/openapi）：推状态、取发件箱、回执 */
@Injectable()
export class WorkbenchSyncService {
  private readonly logger = new Logger(WorkbenchSyncService.name);
  /** 还没建 collabs 表时只记一次（协作条目跳过，别的照常收） */
  private noCollabTable = false;
  /** 还没建 sync_tombstones 表时只记一次（删除照常执行，墓碑写入与清理降级跳过） */
  private noTombstoneTable = false;
  /** 老库还没加 ver 列（42703）时只记一次（自动退回按 rev 写入、裁剪与删除，不整站 500） */
  private noVerColumn = false;
  /** 老库还没加 turns.room_at 列（42703）时只记一次 */
  private noRoomAtColumn = false;
  /** 老库还没加 topics.latest_summary 列（42703）时只记一次 */
  private noLatestSummaryColumn = false;
  /** 历史 turns.room_at / topics.latest_summary 懒回填状态（线上只同步 DDL 时自动补全） */
  private roomAtBackfilled = false;
  private backfillingRoomAt = false;
  private lastRoomAtBackfill = 0;
  private latestSummaryBackfilled = false;
  private backfillingLatestSummary = false;
  private lastLatestSummaryBackfill = 0;
  /** 妙搭模式没有登录表，第一次发现后不再查 */
  private noLoginTable = false;
  /** 整批写（jsonb_to_recordset）在这个库上用不了（语法、函数不认）时不再试，逐条写 */
  private noBatch = false;
  /** 这个进程上次写 last_sync 的时刻（毫秒）：空批 SYNCED_EMPTY_MS 内不再写 */
  private lastSyncWrite = 0;
  /** v70/v80：上次异步清理过期 _data 的时刻（毫秒）与并发锁 */
  private lastStepsClean = 0;
  private cleaningStepsData = false;
  private lastReadOutboxClean = 0;
  private cleaningReadOutbox = false;
  /** v80：上次异步强擦敏感插件 _data（60 秒 TTL）的时刻（毫秒）与并发锁 */
  private lastPluginSensitiveClean = 0;
  private cleaningPluginSensitive = false;
  /** v76：上次异步清理过期删除墓碑的时刻（毫秒）与并发锁 */
  private lastTombstoneClean = 0;
  private cleaningTombstones = false;
  /** v82：上次异步清理旧已回执 note_op:save 行的时刻（毫秒）与并发锁 */
  private lastNoteSaveOutboxClean = 0;
  private cleaningNoteSaveOutbox = false;
  /** data_rev 欠着一次加一：写库中途出错（可能已经写进去一部分）、加一那条语句没成功时记下，下一次推送不管写没写都补加。
   *  进程刚起来也算欠着（上一个进程可能死在写完数据、加一之前） */
  private pendingBump = true;

  constructor(@Inject(WB_DB) private readonly db: Executes) {}

  private scopeItems(items: SyncItem[], node: string): SyncItem[] {
    if (!node) return items;
    const out: SyncItem[] = [];
    for (const it of items) {
      if (it.type === 'topic') {
        const kind: string = str(it.data?.kind);
        if (kind === 'butler' || kind === 'lead') continue;
        out.push({ ...it, data: { ...obj(it.data), node } });
      } else if (it.type === 'turn' || it.type === 'question') {
        out.push({ ...it, data: { ...obj(it.data), node } });
      } else if (it.type === 'settings' && NODE_SETTINGS.includes(it.key)) {
        out.push({ ...it, key: nodeStateName(it.key, node) });
      }
    }
    return out;
  }

  private scopeDeleted(deleted: SyncDeleted[], node: string): SyncDeleted[] {
    if (!node) return deleted;
    const out: SyncDeleted[] = [];
    for (const d of deleted) {
      if (d.type === 'topic' || d.type === 'turn' || d.type === 'question') {
        out.push(d);
      } else if (d.type === 'settings' && NODE_SETTINGS.includes(d.key)) {
        out.push({ ...d, key: nodeStateName(d.key, node) });
      }
    }
    return out;
  }

  async upsert(body: SyncUpsertRequest, node = ''): Promise<SyncUpsertResponse> {
    const rawItems: SyncItem[] = arr<SyncItem>(body?.items);
    const rawDeleted: SyncDeleted[] = arr<SyncDeleted>(body?.deleted);
    if (rawItems.length + rawDeleted.length > MAX_ITEMS) {
      throw new BadRequestException(`一批最多 ${MAX_ITEMS} 条`);
    }
    checkItems(rawItems);
    for (const d of rawDeleted) {
      if (d?.type === 'settings' && !isSettingsKey(str(d.key))) throw new BadRequestException('settings 的 key 不合法（设置键、memory:* 或 plugin:* 键）');
    }
    const items: SyncItem[] = this.scopeItems(rawItems, node);
    const deleted: SyncDeleted[] = this.scopeDeleted(rawDeleted, node);
    let wrote: Wrote;
    let removed = 0;
    let snap: boolean;
    try {
      wrote = await this.writeItems(items);
      snap = wrote.snap;
      for (const d of deleted) {
        if (isSyncType(str(d?.type)) && str(d?.key) && (d.type !== 'settings' || isSettingsKey(d.key) || (node && NODE_SETTINGS.some((k) => d.key === nodeStateName(k, node))))) {
          const n: number = await this.deleteOne(d.type, d.key, verOf(d.ver));
          removed += n;
          if (n > 0 && touchesSnapshot(d.type, node ? d.key.split('@')[0] : d.key)) snap = true;
        }
      }
    } catch (e) {
      if (!node) this.pendingBump = true;
      throw e;
    }
    await this.touchSynced(wrote.n + removed > 0, snap, node);
    if (!node) {
      void this.maybeCleanStepsData();
      void this.maybeCleanPluginSensitiveData();
      if (removed > 0 || wrote.snap) void this.maybeCleanTombstones();
      void this.maybeBackfillRoomAt();
      void this.maybeBackfillLatestSummary();
    }
    return { ok: true, upserted: wrote.n, skipped: rawItems.length - wrote.n, deleted: removed };
  }

  /**
   * 写一批条目（T1082：按类型整批写，一类一条 SQL，不再一条一个往返）。话题的 last_seq 先一条语句删掉推丢了的旧轮次；
   * 专项、话题、轮次、问题、协作各一条 insert ... select from jsonb_to_recordset ... on conflict；设置、登录照旧逐条。
   * 整批写出错（不是闸门忙）就退回逐条写这一类（和以前一模一样），语法、函数不认的库以后都逐条写。
   */
  private async writeItems(items: SyncItem[]): Promise<Wrote> {
    let n = 0;
    let snap = false;
    const groups = new Map<SyncType, SyncItem[]>();
    for (const it of items) {
      const list: SyncItem[] = groups.get(it.type) ?? [];
      list.push(it);
      groups.set(it.type, list);
    }
    if (groups.has('topic') && (await this.trimTurns(groups.get('topic') ?? [])) > 0) snap = true;
    for (const type of BATCH_ORDER) {
      const list: SyncItem[] = lastOfEach(groups.get(type) ?? []);
      if (!list.length) continue;
      const got: number = await this.writeGroup(type, list);
      n += got;
      if (got > 0 && touchesSnapshot(type, '')) snap = true;
    }
    let pluginIndexWrote = false;
    for (const type of ['settings', 'login'] as SyncType[]) {
      for (const it of groups.get(type) ?? []) {
        const got: number = await this.upsertOne(it);
        n += got;
        if (got > 0 && touchesSnapshot(it.type, it.key)) snap = true;
        if (got > 0 && it.type === 'settings' && it.key === 'plugin:index') pluginIndexWrote = true;
      }
    }
    if (pluginIndexWrote) wake('plugin_dirty');
    return { n, snap };
  }

  private markNoVerColumn(): void {
    if (!this.noVerColumn) {
      this.logger.warn('库里缺少 ver 列（42703）：写入、裁剪与删除自动退回按 rev 兼容模式，请执行迁移脚本');
    }
    this.noVerColumn = true;
  }

  private handleMissingColumn(e: unknown): boolean {
    const msg = `${String((e as { message?: unknown })?.message ?? '')} ${String((e as { cause?: { message?: unknown } })?.cause?.message ?? '')}`;
    if (msg.includes('room_at') && !this.noRoomAtColumn) {
      this.noRoomAtColumn = true;
      this.logger.warn('库里缺少 turns.room_at 列（42703）：写入自动退回不写 room_at 列，请执行迁移脚本');
      return true;
    }
    if (msg.includes('latest_summary') && !this.noLatestSummaryColumn) {
      this.noLatestSummaryColumn = true;
      return true;
    }
    if (!this.noVerColumn) {
      this.markNoVerColumn();
      return true;
    }
    if (!this.noRoomAtColumn) {
      this.noRoomAtColumn = true;
      return true;
    }
    return false;
  }

  /** 一类条目整批写；不行退回逐条（4 条一组并行，同以前） */
  private async writeGroup(type: SyncType, list: SyncItem[]): Promise<number> {
    const items: SyncItem[] = type === 'turn' ? dedupeRunningBatch(list) : list;
    if (!this.noBatch) {
      for (let attempt = 0; attempt < 4; attempt += 1) {
        try {
          return await this.batchWrite(type, items);
        } catch (e) {
          if (type === 'collab' && missingTable(e)) {
            if (!this.noCollabTable) this.logger.warn('collabs 表还没建：协作条目先跳过（见 collabs.sql）');
            this.noCollabTable = true;
            return 0;
          }
          if (!this.noTombstoneTable && missingTable(e)) {
            this.noTombstoneTable = true;
            this.logger.warn('sync_tombstones 表还没建：写入暂跳过墓碑防复活检查（请执行迁移脚本）');
            continue;
          }
          if (missingColumn(e) && this.handleMissingColumn(e)) {
            continue;
          }
          if (e instanceof HttpException) throw e;
          const code: string = String((e as { code?: unknown; cause?: { code?: unknown } })?.code ?? (e as { cause?: { code?: unknown } })?.cause?.code ?? '');
          if (code === '42883' || code === '42601' || code === '0A000') this.noBatch = true;
          this.logger.warn(`整批写 ${type} ${items.length} 条出错（${code || (e as Error)?.message || e}），这一类改逐条写`);
          break;
        }
      }
    }
    let n = 0;
    for (let i = 0; i < items.length; i += CHUNK) {
      const results: number[] = await Promise.all(items.slice(i, i + CHUNK).map((it: SyncItem) => this.upsertOne(it)));
      n += results.reduce((a: number, b: number) => a + b, 0);
    }
    return n;
  }

  /** 整批写一类：一条 SQL，返回写进去的行数。列和逐条写（upsertOne）一一对应。
   *  写入守卫：单调版本 excluded.ver > <table>.ver 且内容 rev 变化才落库；
   *  内容 rev 相同但 ver 更大时仅推进 ver = greatest(t.ver, excluded.ver)（不动 _updated_at、不计入 upserted），防止 A-B-A 晚到旧态回退；
   *  老库缺少 ver 列时（this.noVerColumn）平滑退回纯 rev 写入。
   *  compat: old Bridge without ver (excluded.ver = 0) falls back to rev comparison; retire after v76 rollout (docs/compat.md). */
  private async batchWrite(type: SyncType, list: SyncItem[]): Promise<number> {
    const rows = (pick: (it: SyncItem, d: Record<string, unknown>, ver: number) => Record<string, unknown>): string =>
      JSON.stringify(list.map((it: SyncItem) => pick(it, obj(it.data), verOf(it.ver))));
    const alive = (entity: SyncType): ReturnType<typeof sql> => (
      this.noTombstoneTable || this.noVerColumn
        ? sql``
        : sql` where not exists (select 1 from sync_tombstones tb where tb.entity_type = ${entity} and tb.entity_key = x.key and x.ver > 0 and tb.ver >= x.ver)`
    );
    let written: WrittenRow[];
    if (this.noVerColumn) {
      switch (type) {
        case 'project':
          written = await this.writeReturning(sql`insert into projects(key, title, status, rev, data, updated_at)
            select x.key, x.title, x.status, x.rev, x.data, x.updated_at
            from jsonb_to_recordset(${rows((it, d) => ({ key: it.key, title: str(d.title), status: str(d.status, '在做'), rev: str(it.rev), data: d, updated_at: num(d.updated_at) }))}::jsonb)
              as x(key text, title text, status text, rev text, data jsonb, updated_at double precision)
            order by x.key
            on conflict (key) do update set title = excluded.title, status = excluded.status,
              rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where (projects.rev <> excluded.rev or excluded.rev = '')
            returning key, 0 as ver`);
          break;
        case 'topic':
          written = await this.writeReturning(sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
            select x.key, x.project_key, x.number, x.title, x.state, x.unseen, x.rev, x.data, x.updated_at
            from jsonb_to_recordset(${rows((it, d) => ({
              key: it.key, project_key: str(d.project_key) || null, number: typeof d.number === 'number' ? d.number : null, title: str(d.title),
              state: str(d.state, '空闲'), unseen: d.unseen === true, rev: str(it.rev), data: d, updated_at: num(d.updated_at),
            }))}::jsonb)
              as x(key text, project_key text, number integer, title text, state text, unseen boolean, rev text, data jsonb, updated_at double precision)
            order by x.key
            on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
              title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
              data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where (topics.rev <> excluded.rev or excluded.rev = '')
            returning key, 0 as ver`);
          break;
        case 'turn':
          written = await this.writeReturning(
            this.noRoomAtColumn
              ? sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
                  select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.data
                  from jsonb_to_recordset(${rows((it, d) => ({
                    key: it.key, topic_key: str(d.topic_key), seq: num(d.seq), role: str(d.role, 'agent'), status: str(d.status, 'done'),
                    body: clipBody(str(d.body)), rev: str(it.rev), data: { ...d, body: undefined },
                  }))}::jsonb)
                    as x(key text, topic_key text, seq integer, role text, status text, body text, rev text, data jsonb)
                  order by x.key
                  on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                    role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                    data = excluded.data, _updated_at = now()
                  where (turns.rev <> excluded.rev or excluded.rev = '')
                  returning key, 0 as ver`
              : sql`insert into turns(key, topic_key, seq, role, status, body, rev, data, room_at)
                  select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.data, x.room_at
                  from jsonb_to_recordset(${rows((it, d) => {
                    const role: string = str(d.role, 'agent');
                    return {
                      key: it.key, topic_key: str(d.topic_key), seq: num(d.seq), role, status: str(d.status, 'done'),
                      body: clipBody(str(d.body)), rev: str(it.rev), data: { ...d, body: undefined }, room_at: turnRoomAtOf(d, role),
                    };
                  })}::jsonb)
                    as x(key text, topic_key text, seq integer, role text, status text, body text, rev text, data jsonb, room_at double precision)
                  order by x.key
                  on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                    role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                    data = excluded.data, room_at = excluded.room_at, _updated_at = now()
                  where (turns.rev <> excluded.rev or excluded.rev = '')
                  returning key, 0 as ver`,
          );
          break;
        case 'question':
          written = await this.writeReturning(sql`insert into questions(key, topic_key, turn_key, state, rev, data)
            select x.key, x.topic_key, x.turn_key, x.state, x.rev, x.data
            from jsonb_to_recordset(${rows((it, d) => ({
              key: it.key, topic_key: str(d.topic_key), turn_key: str(d.turn_key) || null, state: str(d.state, 'open'), rev: str(it.rev), data: d,
            }))}::jsonb)
              as x(key text, topic_key text, turn_key text, state text, rev text, data jsonb)
            order by x.key
            on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
              state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
            where (questions.rev <> excluded.rev or excluded.rev = '')
            returning key, 0 as ver`);
          break;
        case 'collab':
          if (this.noCollabTable) return 0;
          written = await this.writeReturning(sql`insert into collabs(key, integrator, state, rev, data, updated_at)
            select x.key, x.integrator, x.state, x.rev, x.data, x.updated_at
            from jsonb_to_recordset(${rows((it, d) => ({
              key: it.key, integrator: str(d.integrator), state: str(d.state, 'open'), rev: str(it.rev), data: d, updated_at: num(d.updated_at),
            }))}::jsonb)
              as x(key text, integrator text, state text, rev text, data jsonb, updated_at double precision)
            order by x.key
            on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
              data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where (collabs.rev <> excluded.rev or excluded.rev = '')
            returning key, 0 as ver`);
          break;
        default:
          throw new Error(`不整批写 ${type}`);
      }
      if (type === 'turn' && written.length) {
        const writtenSet = new Set<string>(written.map((r: WrittenRow) => r.key));
        await this.reconcileRunningTurns(list, writtenSet);
        await this.refreshTopicsLatestSummary(list.filter((it) => writtenSet.has(it.key)).map((it) => str(obj(it.data).topic_key)));
      }
      return written.length;
    }
    switch (type) {
      case 'project':
        written = await this.writeReturning(sql`with src as (
            select x.key, x.title, x.status, x.rev, x.ver, x.data, x.updated_at
            from jsonb_to_recordset(${rows((it, d, ver) => ({ key: it.key, title: str(d.title), status: str(d.status, '在做'), rev: str(it.rev), ver, data: d, updated_at: num(d.updated_at) }))}::jsonb)
              as x(key text, title text, status text, rev text, ver bigint, data jsonb, updated_at double precision)${alive('project')}
          ), bumped as (
            update projects t set ver = greatest(t.ver, x.ver)
            from src x
            where t.key = x.key and x.ver > t.ver and x.rev <> '' and t.rev = x.rev
            returning t.key
          )
          insert into projects(key, title, status, rev, ver, data, updated_at)
          select x.key, x.title, x.status, x.rev, x.ver, x.data, x.updated_at
          from src x
          where not exists (select 1 from bumped b where b.key = x.key)
          order by x.key
          on conflict (key) do update set title = excluded.title, status = excluded.status,
            rev = excluded.rev, ver = greatest(projects.ver, excluded.ver), data = excluded.data,
            updated_at = excluded.updated_at, _updated_at = now()
          where (excluded.ver = 0 or excluded.ver > projects.ver)
            and (projects.rev <> excluded.rev or excluded.rev = '')
          returning key, ver`);
        break;
      case 'topic':
        written = await this.writeReturning(sql`with src as (
            select x.key, x.project_key, x.number, x.title, x.state, x.unseen, x.rev, x.ver, x.data, x.updated_at
            from jsonb_to_recordset(${rows((it, d, ver) => ({
              key: it.key, project_key: str(d.project_key) || null, number: typeof d.number === 'number' ? d.number : null, title: str(d.title),
              state: str(d.state, '空闲'), unseen: d.unseen === true, rev: str(it.rev), ver, data: d, updated_at: num(d.updated_at),
            }))}::jsonb)
              as x(key text, project_key text, number integer, title text, state text, unseen boolean, rev text, ver bigint, data jsonb, updated_at double precision)${alive('topic')}
          ), bumped as (
            update topics t set ver = greatest(t.ver, x.ver)
            from src x
            where t.key = x.key and x.ver > t.ver and x.rev <> '' and t.rev = x.rev
            returning t.key
          )
          insert into topics(key, project_key, number, title, state, unseen, rev, ver, data, updated_at)
          select x.key, x.project_key, x.number, x.title, x.state, x.unseen, x.rev, x.ver, x.data, x.updated_at
          from src x
          where not exists (select 1 from bumped b where b.key = x.key)
          order by x.key
          on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
            title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
            ver = greatest(topics.ver, excluded.ver), data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where (excluded.ver = 0 or excluded.ver > topics.ver)
            and (topics.rev <> excluded.rev or excluded.rev = '')
          returning key, ver`);
        break;
      case 'turn':
        written = await this.writeReturning(
          this.noRoomAtColumn
            ? sql`with src as (
                select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.ver, x.data
                from jsonb_to_recordset(${rows((it, d, ver) => ({
                  key: it.key, topic_key: str(d.topic_key), seq: num(d.seq), role: str(d.role, 'agent'), status: str(d.status, 'done'),
                  body: clipBody(str(d.body)), rev: str(it.rev), ver, data: { ...d, body: undefined },
                }))}::jsonb)
                  as x(key text, topic_key text, seq integer, role text, status text, body text, rev text, ver bigint, data jsonb)${alive('turn')}
              ), bumped as (
                update turns t set ver = greatest(t.ver, x.ver)
                from src x
                where t.key = x.key and x.ver > t.ver and x.rev <> '' and t.rev = x.rev
                returning t.key
              )
              insert into turns(key, topic_key, seq, role, status, body, rev, ver, data)
              select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.ver, x.data
              from src x
              where not exists (select 1 from bumped b where b.key = x.key)
              order by x.key
              on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                ver = greatest(turns.ver, excluded.ver), data = excluded.data, _updated_at = now()
              where (excluded.ver = 0 or excluded.ver > turns.ver)
                and (turns.rev <> excluded.rev or excluded.rev = '')
              returning key, ver`
            : sql`with src as (
                select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.ver, x.data, x.room_at
                from jsonb_to_recordset(${rows((it, d, ver) => {
                  const role: string = str(d.role, 'agent');
                  return {
                    key: it.key, topic_key: str(d.topic_key), seq: num(d.seq), role, status: str(d.status, 'done'),
                    body: clipBody(str(d.body)), rev: str(it.rev), ver, data: { ...d, body: undefined }, room_at: turnRoomAtOf(d, role),
                  };
                })}::jsonb)
                  as x(key text, topic_key text, seq integer, role text, status text, body text, rev text, ver bigint, data jsonb, room_at double precision)${alive('turn')}
              ), bumped as (
                update turns t set ver = greatest(t.ver, x.ver)
                from src x
                where t.key = x.key and x.ver > t.ver and x.rev <> '' and t.rev = x.rev
                returning t.key
              )
              insert into turns(key, topic_key, seq, role, status, body, rev, ver, data, room_at)
              select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.ver, x.data, x.room_at
              from src x
              where not exists (select 1 from bumped b where b.key = x.key)
              order by x.key
              on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                ver = greatest(turns.ver, excluded.ver), data = excluded.data, room_at = excluded.room_at, _updated_at = now()
              where (excluded.ver = 0 or excluded.ver > turns.ver)
                and (turns.rev <> excluded.rev or excluded.rev = '')
              returning key, ver`,
        );
        break;
      case 'question':
        written = await this.writeReturning(sql`with src as (
            select x.key, x.topic_key, x.turn_key, x.state, x.rev, x.ver, x.data
            from jsonb_to_recordset(${rows((it, d, ver) => ({
              key: it.key, topic_key: str(d.topic_key), turn_key: str(d.turn_key) || null, state: str(d.state, 'open'), rev: str(it.rev), ver, data: d,
            }))}::jsonb)
              as x(key text, topic_key text, turn_key text, state text, rev text, ver bigint, data jsonb)${alive('question')}
          ), bumped as (
            update questions t set ver = greatest(t.ver, x.ver)
            from src x
            where t.key = x.key and x.ver > t.ver and x.rev <> '' and t.rev = x.rev
            returning t.key
          )
          insert into questions(key, topic_key, turn_key, state, rev, ver, data)
          select x.key, x.topic_key, x.turn_key, x.state, x.rev, x.ver, x.data
          from src x
          where not exists (select 1 from bumped b where b.key = x.key)
          order by x.key
          on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
            state = excluded.state, rev = excluded.rev, ver = greatest(questions.ver, excluded.ver),
            data = excluded.data, _updated_at = now()
          where (excluded.ver = 0 or excluded.ver > questions.ver)
            and (questions.rev <> excluded.rev or excluded.rev = '')
          returning key, ver`);
        break;
      case 'collab':
        if (this.noCollabTable) return 0;
        written = await this.writeReturning(sql`with src as (
            select x.key, x.integrator, x.state, x.rev, x.ver, x.data, x.updated_at
            from jsonb_to_recordset(${rows((it, d, ver) => ({
              key: it.key, integrator: str(d.integrator), state: str(d.state, 'open'), rev: str(it.rev), ver, data: d, updated_at: num(d.updated_at),
            }))}::jsonb)
              as x(key text, integrator text, state text, rev text, ver bigint, data jsonb, updated_at double precision)
          ), bumped as (
            update collabs t set ver = greatest(t.ver, x.ver)
            from src x
            where t.key = x.key and x.ver > t.ver and x.rev <> '' and t.rev = x.rev
            returning t.key
          )
          insert into collabs(key, integrator, state, rev, ver, data, updated_at)
          select x.key, x.integrator, x.state, x.rev, x.ver, x.data, x.updated_at
          from src x
          where not exists (select 1 from bumped b where b.key = x.key)
          order by x.key
          on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
            ver = greatest(collabs.ver, excluded.ver), data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where (excluded.ver = 0 or excluded.ver > collabs.ver)
            and (collabs.rev <> excluded.rev or excluded.rev = '')
          returning key, ver`);
        break;
      default:
        throw new Error(`不整批写 ${type}`);
    }
    if (written.length) await this.clearTombstones(type, written);
    if (type === 'turn' && written.length) {
      const writtenSet = new Set<string>(written.map((r: WrittenRow) => r.key));
      await this.reconcileRunningTurns(list, writtenSet);
      await this.refreshTopicsLatestSummary(list.filter((it) => writtenSet.has(it.key)).map((it) => str(obj(it.data).topic_key)));
    }
    return written.length;
  }

  /**
   * 写入新轮次后清掉同一话题残余的旧在跑行：
   * 1）新写入非事件在跑轮时，同一话题同轨只保留最新这一条在跑；
   * 2）新写入带 job_id 的已结束轮时，清掉同一话题同 job_id 落在旧 seq 上的在跑残余。
   * 写墓碑时记录被删旧行自己的 ver（不抬高到新轮 ver），既让前端清掉旧缓存，又不拦住同一 key 后续写入的新事件行。
   */
  private async reconcileRunningTurns(list: SyncItem[], writtenKeys: ReadonlySet<string>): Promise<void> {
    if (!writtenKeys.size) return;
    interface ActiveSpec { topic_key: string; track: number; key: string; ver: number }
    interface EndedSpec { topic_key: string; job_id: string; key: string; ver: number }
    const activeByGroup = new Map<string, ActiveSpec>();
    const activeJobs = new Set<string>();
    const endedByJob = new Map<string, EndedSpec>();
    for (const it of list) {
      if (!writtenKeys.has(it.key)) continue;
      const d: Record<string, unknown> = obj(it.data);
      const topicKey: string = str(d.topic_key);
      if (!topicKey || str(d.role, 'agent') === 'event') continue;
      const status: string = str(d.status, 'done');
      const ver: number = verOf(it.ver);
      const jobId: string = turnJobId(d);
      if (status === 'running') {
        const track: number = turnTrackNum(d);
        activeByGroup.set(`${topicKey}::${track}`, { topic_key: topicKey, track, key: it.key, ver });
        if (jobId) activeJobs.add(`${topicKey}::${jobId}`);
      } else if (jobId) {
        const jk = `${topicKey}::${jobId}`;
        const prev = endedByJob.get(jk);
        if (!prev || ver >= prev.ver) endedByJob.set(jk, { topic_key: topicKey, job_id: jobId, key: it.key, ver });
      }
    }
    const actives: ActiveSpec[] = [...activeByGroup.values()];
    const endeds: EndedSpec[] = [...endedByJob.entries()]
      .filter(([jk]) => !activeJobs.has(jk))
      .map(([, spec]) => spec);
    if (!actives.length && !endeds.length) return;
    const pruned: TombstoneRow[] = [];
    const runPrune = async (): Promise<void> => {
      if (actives.length) {
        if (!this.noBatch) {
          const res = await this.db.execute(
            this.noVerColumn
              ? sql`delete from turns u
                  using jsonb_to_recordset(${JSON.stringify(actives)}::jsonb) as x(topic_key text, track integer, key text, ver bigint)
                  where u.topic_key = x.topic_key and u.key <> x.key and u.role <> 'event' and u.status = 'running'
                    and coalesce(case when jsonb_typeof(u.data->'track') = 'number' then (u.data->>'track')::int end, 0) = x.track
                  returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, 0::bigint as ver`
              : sql`delete from turns u
                  using jsonb_to_recordset(${JSON.stringify(actives)}::jsonb) as x(topic_key text, track integer, key text, ver bigint)
                  where u.topic_key = x.topic_key and u.key <> x.key and u.role <> 'event' and u.status = 'running'
                    and coalesce(case when jsonb_typeof(u.data->'track') = 'number' then (u.data->>'track')::int end, 0) = x.track
                    and (x.ver = 0 or u.ver <= x.ver)
                  returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, u.ver as ver`,
          );
          pruned.push(...asRows<TombstoneRow>(res));
        } else {
          for (const a of actives) {
            const v = sqlBigInt(a.ver);
            const res = await this.db.execute(
              this.noVerColumn
                ? sql`delete from turns u
                    where u.topic_key = ${a.topic_key} and u.key <> ${a.key} and u.role <> 'event' and u.status = 'running'
                      and coalesce(case when jsonb_typeof(u.data->'track') = 'number' then (u.data->>'track')::int end, 0) = ${a.track}
                    returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, 0::bigint as ver`
                : sql`delete from turns u
                    where u.topic_key = ${a.topic_key} and u.key <> ${a.key} and u.role <> 'event' and u.status = 'running'
                      and coalesce(case when jsonb_typeof(u.data->'track') = 'number' then (u.data->>'track')::int end, 0) = ${a.track}
                      and (${v} = 0 or u.ver <= ${v})
                    returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, u.ver as ver`,
            );
            pruned.push(...asRows<TombstoneRow>(res));
          }
        }
      }
      if (endeds.length) {
        if (!this.noBatch) {
          const res = await this.db.execute(
            this.noVerColumn
              ? sql`delete from turns u
                  using jsonb_to_recordset(${JSON.stringify(endeds)}::jsonb) as x(topic_key text, job_id text, key text, ver bigint)
                  where u.topic_key = x.topic_key and u.key <> x.key and u.role <> 'event' and u.status = 'running'
                    and coalesce(u.data->>'job_id', '') = x.job_id
                  returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, 0::bigint as ver`
              : sql`delete from turns u
                  using jsonb_to_recordset(${JSON.stringify(endeds)}::jsonb) as x(topic_key text, job_id text, key text, ver bigint)
                  where u.topic_key = x.topic_key and u.key <> x.key and u.role <> 'event' and u.status = 'running'
                    and coalesce(u.data->>'job_id', '') = x.job_id
                    and (x.ver = 0 or u.ver <= x.ver)
                  returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, u.ver as ver`,
          );
          pruned.push(...asRows<TombstoneRow>(res));
        } else {
          for (const e of endeds) {
            const v = sqlBigInt(e.ver);
            const res = await this.db.execute(
              this.noVerColumn
                ? sql`delete from turns u
                    where u.topic_key = ${e.topic_key} and u.key <> ${e.key} and u.role <> 'event' and u.status = 'running'
                      and coalesce(u.data->>'job_id', '') = ${e.job_id}
                    returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, 0::bigint as ver`
                : sql`delete from turns u
                    where u.topic_key = ${e.topic_key} and u.key <> ${e.key} and u.role <> 'event' and u.status = 'running'
                      and coalesce(u.data->>'job_id', '') = ${e.job_id}
                      and (${v} = 0 or u.ver <= ${v})
                    returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, u.ver as ver`,
            );
            pruned.push(...asRows<TombstoneRow>(res));
          }
        }
      }
    };
    try {
      await runPrune();
    } catch (e) {
      if (!this.noVerColumn && missingColumn(e)) {
        this.markNoVerColumn();
        pruned.length = 0;
        await runPrune();
      } else {
        throw e;
      }
    }
    if (pruned.length) await this.recordTombstones(pruned);
  }

  /**
   * 话题带 last_seq 时删除 seq 更大的推丢旧轮次，并同步写入删除墓碑；
   * 单调版本保护：旧批话题晚到（x.ver < topics.ver 或 x.ver < turns.ver）绝不误删新一轮（compat: x.ver = 0 按旧逻辑执行）。
   * 老库缺少 ver 列时平滑退回不带 ver 条件的裁剪。
   */
  private async trimTurns(topics: SyncItem[]): Promise<number> {
    const byKey = new Map<string, { key: string; last_seq: number; ver: number }>();
    for (const it of topics) {
      const d: Record<string, unknown> = obj(it.data);
      if (typeof d.last_seq === 'number' && Number.isFinite(d.last_seq) && d.last_seq >= 0) {
        const ver: number = verOf(it.ver);
        const prev = byKey.get(it.key);
        if (!prev || ver >= prev.ver) byKey.set(it.key, { key: it.key, last_seq: Math.floor(d.last_seq), ver });
      }
    }
    const trims = [...byKey.values()];
    if (!trims.length) return 0;
    const runBatch = (): Promise<unknown> => (
      this.noVerColumn
        ? this.db.execute(sql`delete from turns u
            using jsonb_to_recordset(${JSON.stringify(trims)}::jsonb) as x(key text, last_seq integer, ver bigint)
            where u.topic_key = x.key and u.seq > x.last_seq
            returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, x.ver as ver`)
        : this.db.execute(sql`delete from turns u
            using (
              select x.key, x.last_seq, x.ver, coalesce(t.ver, 0) as tver
              from jsonb_to_recordset(${JSON.stringify(trims)}::jsonb) as x(key text, last_seq integer, ver bigint)
              left join topics t on t.key = x.key
            ) q
            where u.topic_key = q.key
              and u.seq > q.last_seq
              and (q.ver = 0 or (q.tver <= q.ver and u.ver <= q.ver))
            returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, greatest(u.ver, q.ver) as ver`)
    );
    let removed: TombstoneRow[] = [];
    if (!this.noBatch) {
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          const res = await runBatch();
          removed = asRows<TombstoneRow>(res);
          if (removed.length) await this.recordTombstones(removed);
          return removed.length;
        } catch (e) {
          if (!this.noVerColumn && missingColumn(e)) {
            this.markNoVerColumn();
            continue;
          }
          if (e instanceof HttpException) throw e;
          this.logger.warn(`整批删旧轮次出错（${(e as Error)?.message || e}），改逐个话题删`);
          break;
        }
      }
    }
    for (const t of trims) {
      const v = sqlBigInt(t.ver);
      const runOne = (): Promise<unknown> => (
        this.noVerColumn
          ? this.db.execute(sql`delete from turns u
              where u.topic_key = ${t.key} and u.seq > ${t.last_seq}
              returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, ${v} as ver`)
          : this.db.execute(sql`delete from turns u
              where u.topic_key = ${t.key}
                and u.seq > ${t.last_seq}
                and (${v} = 0 or (
                  coalesce((select ver from topics where key = ${t.key}), 0) <= ${v}
                  and u.ver <= ${v}
                ))
              returning 'turn'::text as entity_type, u.key as entity_key, u.topic_key, greatest(u.ver, ${v}) as ver`)
      );
      try {
        removed.push(...asRows<TombstoneRow>(await runOne()));
      } catch (e) {
        if (!this.noVerColumn && missingColumn(e)) {
          this.markNoVerColumn();
          removed.push(...asRows<TombstoneRow>(await runOne()));
        } else {
          throw e;
        }
      }
    }
    if (removed.length) await this.recordTombstones(removed);
    return removed.length;
  }

  /** 逐条写（整批写不行时、设置和登录条目）：返回 1 表示写入，0 表示旧版本或 rev 相同被跳过 */
  private async upsertOne(it: SyncItem): Promise<number> {
    const d: Record<string, unknown> = obj(it.data);
    const rev: string = str(it.rev);
    const ver: number = verOf(it.ver);
    if (it.type === 'settings') return this.writeSettings(it.key, rev, ver, d);
    if (it.type === 'login') return this.loginDecide(it.key, str(d.decision));
    const verSql = sqlBigInt(ver);
    const json: string = JSON.stringify(d);
    const runOnce = async (): Promise<number> => {
      if (this.noVerColumn) {
        let written: WrittenRow[] = [];
        switch (it.type) {
          case 'project':
            written = await this.writeReturning(sql`insert into projects(key, title, status, rev, data, updated_at)
              values (${it.key}, ${str(d.title)}, ${str(d.status, '在做')}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
              on conflict (key) do update set title = excluded.title, status = excluded.status,
                rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
              where (projects.rev <> excluded.rev or excluded.rev = '')
              returning key, 0 as ver`);
            break;
          case 'topic':
            written = await this.writeReturning(sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
              values (${it.key}, ${str(d.project_key) || null}, ${typeof d.number === 'number' ? d.number : null},
                ${str(d.title)}, ${str(d.state, '空闲')}, ${d.unseen === true}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
              on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
                title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
                data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
              where (topics.rev <> excluded.rev or excluded.rev = '')
              returning key, 0 as ver`);
            break;
          case 'turn': {
            const body: string = clipBody(str(d.body));
            const rest: string = JSON.stringify({ ...d, body: undefined });
            const role: string = str(d.role, 'agent');
            written = await this.writeReturning(
              this.noRoomAtColumn
                ? sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
                    values (${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${role},
                      ${str(d.status, 'done')}, ${body}, ${rev}, ${rest}::jsonb)
                    on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                      role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                      data = excluded.data, _updated_at = now()
                    where (turns.rev <> excluded.rev or excluded.rev = '')
                    returning key, 0 as ver`
                : sql`insert into turns(key, topic_key, seq, role, status, body, rev, data, room_at)
                    values (${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${role},
                      ${str(d.status, 'done')}, ${body}, ${rev}, ${rest}::jsonb, ${turnRoomAtOf(d, role)})
                    on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                      role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                      data = excluded.data, room_at = excluded.room_at, _updated_at = now()
                    where (turns.rev <> excluded.rev or excluded.rev = '')
                    returning key, 0 as ver`,
            );
            break;
          }
          case 'question':
            written = await this.writeReturning(sql`insert into questions(key, topic_key, turn_key, state, rev, data)
              values (${it.key}, ${str(d.topic_key)}, ${str(d.turn_key) || null}, ${str(d.state, 'open')}, ${rev}, ${json}::jsonb)
              on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
                state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
              where (questions.rev <> excluded.rev or excluded.rev = '')
              returning key, 0 as ver`);
            break;
          case 'collab':
            return this.collabWrite(sql`insert into collabs(key, integrator, state, rev, data, updated_at)
              values (${it.key}, ${str(d.integrator)}, ${str(d.state, 'open')}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
              on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
                data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
              where (collabs.rev <> excluded.rev or excluded.rev = '')
              returning 1 as n`);
          default:
            return 0;
        }
        if (it.type === 'turn' && written.length) {
          await this.reconcileRunningTurns([it], new Set<string>([it.key]));
          await this.refreshTopicsLatestSummary([str(d.topic_key)]);
        }
        return written.length;
      }
      const aliveOne = (entity: SyncType): ReturnType<typeof sql> => (
        this.noTombstoneTable || ver <= 0
          ? sql``
          : sql` and not exists (select 1 from sync_tombstones tb where tb.entity_type = ${entity} and tb.entity_key = ${it.key} and tb.ver >= ${verSql})`
      );
      let written: WrittenRow[] = [];
      switch (it.type) {
        case 'project':
          written = await this.writeReturning(sql`with bumped as (
              update projects set ver = greatest(ver, ${verSql})
              where key = ${it.key} and ${verSql} > ver and ${rev} <> '' and rev = ${rev}
              returning key
            )
            insert into projects(key, title, status, rev, ver, data, updated_at)
            select ${it.key}, ${str(d.title)}, ${str(d.status, '在做')}, ${rev}, ${verSql}, ${json}::jsonb, ${num(d.updated_at)}
            where not exists (select 1 from bumped)${aliveOne('project')}
            on conflict (key) do update set title = excluded.title, status = excluded.status,
              rev = excluded.rev, ver = greatest(projects.ver, excluded.ver), data = excluded.data,
              updated_at = excluded.updated_at, _updated_at = now()
            where (excluded.ver = 0 or excluded.ver > projects.ver)
              and (projects.rev <> excluded.rev or excluded.rev = '')
            returning key, ver`);
          break;
        case 'topic':
          // last_seq 的旧轮次已由 trimTurns 删过
          written = await this.writeReturning(sql`with bumped as (
              update topics set ver = greatest(ver, ${verSql})
              where key = ${it.key} and ${verSql} > ver and ${rev} <> '' and rev = ${rev}
              returning key
            )
            insert into topics(key, project_key, number, title, state, unseen, rev, ver, data, updated_at)
            select ${it.key}, ${str(d.project_key) || null}, ${typeof d.number === 'number' ? d.number : null},
              ${str(d.title)}, ${str(d.state, '空闲')}, ${d.unseen === true}, ${rev}, ${verSql}, ${json}::jsonb, ${num(d.updated_at)}
            where not exists (select 1 from bumped)${aliveOne('topic')}
            on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
              title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
              ver = greatest(topics.ver, excluded.ver), data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where (excluded.ver = 0 or excluded.ver > topics.ver)
              and (topics.rev <> excluded.rev or excluded.rev = '')
            returning key, ver`);
          break;
        case 'turn': {
          const body: string = clipBody(str(d.body));
          const rest: string = JSON.stringify({ ...d, body: undefined });
          const role: string = str(d.role, 'agent');
          written = await this.writeReturning(
            this.noRoomAtColumn
              ? sql`with bumped as (
                  update turns set ver = greatest(ver, ${verSql})
                  where key = ${it.key} and ${verSql} > ver and ${rev} <> '' and rev = ${rev}
                  returning key
                )
                insert into turns(key, topic_key, seq, role, status, body, rev, ver, data)
                select ${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${role},
                  ${str(d.status, 'done')}, ${body}, ${rev}, ${verSql}, ${rest}::jsonb
                where not exists (select 1 from bumped)${aliveOne('turn')}
                on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                  role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                  ver = greatest(turns.ver, excluded.ver), data = excluded.data, _updated_at = now()
                where (excluded.ver = 0 or excluded.ver > turns.ver)
                  and (turns.rev <> excluded.rev or excluded.rev = '')
                returning key, ver`
              : sql`with bumped as (
                  update turns set ver = greatest(ver, ${verSql})
                  where key = ${it.key} and ${verSql} > ver and ${rev} <> '' and rev = ${rev}
                  returning key
                )
                insert into turns(key, topic_key, seq, role, status, body, rev, ver, data, room_at)
                select ${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${role},
                  ${str(d.status, 'done')}, ${body}, ${rev}, ${verSql}, ${rest}::jsonb, ${turnRoomAtOf(d, role)}
                where not exists (select 1 from bumped)${aliveOne('turn')}
                on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
                  role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
                  ver = greatest(turns.ver, excluded.ver), data = excluded.data, room_at = excluded.room_at, _updated_at = now()
                where (excluded.ver = 0 or excluded.ver > turns.ver)
                  and (turns.rev <> excluded.rev or excluded.rev = '')
                returning key, ver`,
          );
          break;
        }
        case 'question':
          written = await this.writeReturning(sql`with bumped as (
              update questions set ver = greatest(ver, ${verSql})
              where key = ${it.key} and ${verSql} > ver and ${rev} <> '' and rev = ${rev}
              returning key
            )
            insert into questions(key, topic_key, turn_key, state, rev, ver, data)
            select ${it.key}, ${str(d.topic_key)}, ${str(d.turn_key) || null}, ${str(d.state, 'open')},
              ${rev}, ${verSql}, ${json}::jsonb
            where not exists (select 1 from bumped)${aliveOne('question')}
            on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
              state = excluded.state, rev = excluded.rev, ver = greatest(questions.ver, excluded.ver),
              data = excluded.data, _updated_at = now()
            where (excluded.ver = 0 or excluded.ver > questions.ver)
              and (questions.rev <> excluded.rev or excluded.rev = '')
            returning key, ver`);
          break;
        case 'collab': {
          // 整条协作存进 data，汇总方和状态另存一列供话题页按参与方检索
          const n: number = await this.collabWrite(sql`with bumped as (
              update collabs set ver = greatest(ver, ${verSql})
              where key = ${it.key} and ${verSql} > ver and ${rev} <> '' and rev = ${rev}
              returning key
            )
            insert into collabs(key, integrator, state, rev, ver, data, updated_at)
            select ${it.key}, ${str(d.integrator)}, ${str(d.state, 'open')}, ${rev}, ${verSql}, ${json}::jsonb, ${num(d.updated_at)}
            where not exists (select 1 from bumped)
            on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
              ver = greatest(collabs.ver, excluded.ver), data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where (excluded.ver = 0 or excluded.ver > collabs.ver)
              and (collabs.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`);
          if (n > 0) await this.clearTombstones('collab', [{ key: it.key, ver }]);
          return n;
        }
        default:
          return 0;
      }
      if (written.length) await this.clearTombstones(it.type, written);
      if (it.type === 'turn' && written.length) {
        await this.reconcileRunningTurns([it], new Set<string>([it.key]));
        await this.refreshTopicsLatestSummary([str(d.topic_key)]);
      }
      return written.length;
    };
    for (let attempt = 0; attempt < 4; attempt += 1) {
      try {
        return await runOnce();
      } catch (e) {
        if (it.type !== 'collab' && !this.noTombstoneTable && missingTable(e)) {
          this.noTombstoneTable = true;
          this.logger.warn('sync_tombstones 表还没建：逐条写入暂跳过墓碑检查（请执行迁移脚本）');
          continue;
        }
        if (missingColumn(e) && this.handleMissingColumn(e)) {
          continue;
        }
        throw e;
      }
    }
    return 0;
  }

  /** 自托管（T653）：用户在飞书点了允许或拒绝。只改还没处理、没过期的请求；妙搭模式没有 login_requests 表，跳过不报错（同 collabs） */
  private async loginDecide(id: string, decision: string): Promise<number> {
    if (decision !== 'approved' && decision !== 'denied') throw new BadRequestException('login 的 decision 只能是 approved 或 denied');
    if (this.noLoginTable) return 0;
    try {
      return await this.write(sql`update login_requests set state = ${decision}, decided_at = now(), _updated_at = now()
        where id = ${id} and state = 'pending' and expires_at > now() returning 1 as n`);
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.noLoginTable = true;
      this.logger.warn('login_requests 表不存在（不是自托管库）：login 条目跳过');
      return 0;
    }
  }

  /** collabs 表还没建（新网页先上、库还没迁）：这一条跳过、记一次日志，同一批别的条目照常写，Covey 那边不会整批重试 */
  private async collabWrite(query: ReturnType<typeof sql>): Promise<number> {
    if (this.noCollabTable) return 0;
    try {
      return await this.write(query);
    } catch (e) {
      if (!missingTable(e)) throw e;
      if (!this.noCollabTable) this.logger.warn('collabs 表还没建：协作条目先跳过（见 collabs.sql）');
      this.noCollabTable = true;
      return 0;
    }
  }

  /** 设置类条目存进 sync_state，按单调 ver 防旧写覆盖，rev 相同但 ver 更大时仅抬高 jsonb.ver 防 A-B-A 回退；老 Bridge 无 ver（ver=0）兼容按 rev 写入 */
  private async writeSettings(name: string, rev: string, ver: number, data: Record<string, unknown>): Promise<number> {
    const verSql = sqlBigInt(ver);
    const value: string = JSON.stringify({ rev, ver, data, at: new Date().toISOString() });
    return this.write(sql`with bumped as (
        update sync_state
        set value = jsonb_set(value, '{ver}', to_jsonb(${verSql}))
        where name = ${name}
          and ${verSql} > (case when jsonb_typeof(value->'ver') = 'number' then (value->>'ver')::bigint else 0 end)
          and ${rev} <> ''
          and value->>'rev' = ${rev}
        returning 1 as n
      )
      insert into sync_state(name, value)
      select ${name}, ${value}::jsonb
      where not exists (select 1 from bumped)
      on conflict (name) do update set value = case
          when ${verSql} > 0 then excluded.value
          else jsonb_set(excluded.value, '{ver}', coalesce(sync_state.value->'ver', '0'::jsonb))
        end,
        _updated_at = now()
      where (${verSql} = 0 or ${verSql} > (case when jsonb_typeof(sync_state.value->'ver') = 'number' then (sync_state.value->>'ver')::bigint else 0 end))
        and (${rev} = '' or sync_state.value->>'rev' is distinct from ${rev})
      returning 1 as n`);
  }

  private async write(query: ReturnType<typeof sql>): Promise<number> {
    return asRows<{ n: number }>(await this.db.execute(query)).length;
  }

  private async writeReturning(query: ReturnType<typeof sql>): Promise<WrittenRow[]> {
    return asRows<{ key: string; ver: unknown }>(await this.db.execute(query)).map((r) => ({ key: str(r.key), ver: verOf(r.ver) }));
  }

  /** 实体重新写入（如 30 天外老话题被唤醒取回）时，清理版本不高于它的旧墓碑 */
  private async clearTombstones(type: SyncType, written: WrittenRow[]): Promise<void> {
    if (!written.length || this.noTombstoneTable) return;
    try {
      await this.db.execute(sql`delete from sync_tombstones s
        using jsonb_to_recordset(${JSON.stringify(written)}::jsonb) as x(key text, ver bigint)
        where s.entity_type = ${type}
          and s.entity_key = x.key
          and (x.ver = 0 or s.ver <= x.ver)`);
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.noTombstoneTable = true;
      this.logger.warn('sync_tombstones 表还没建：墓碑清理暂跳过（请执行迁移脚本）');
    }
  }

  /** 记录轻量删除墓碑（按 (entity_type, entity_key) 合并保留较大 ver），供快照与轮次增量把删除传给浏览器 */
  private async recordTombstones(entries: TombstoneRow[]): Promise<void> {
    if (!entries.length || this.noTombstoneTable) return;
    const dedup = new Map<string, TombstoneRow>();
    for (const row of entries) {
      const k = `${row.entity_type}:${row.entity_key}`;
      const v: number = verOf(row.ver);
      const prev = dedup.get(k);
      if (!prev || v >= prev.ver) {
        dedup.set(k, {
          entity_type: row.entity_type,
          entity_key: row.entity_key,
          topic_key: row.topic_key || null,
          ver: v,
        });
      }
    }
    const list: TombstoneRow[] = [...dedup.values()];
    try {
      await this.db.execute(sql`insert into sync_tombstones(entity_type, entity_key, topic_key, ver, deleted_at, _updated_at)
        select x.entity_type, x.entity_key, x.topic_key, x.ver, now(), now()
        from jsonb_to_recordset(${JSON.stringify(list)}::jsonb)
          as x(entity_type text, entity_key text, topic_key text, ver bigint)
        order by x.entity_type, x.entity_key
        on conflict (entity_type, entity_key) do update set
          topic_key = coalesce(excluded.topic_key, sync_tombstones.topic_key),
          ver = greatest(sync_tombstones.ver, excluded.ver),
          deleted_at = now(),
          _updated_at = now()`);
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.noTombstoneTable = true;
      this.logger.warn('sync_tombstones 表还没建：删除墓碑写入暂跳过（请执行迁移脚本）');
    }
  }

  private async deleteOne(type: string, key: string, delVer = 0): Promise<number> {
    if (type === 'login') return 0;
    const v = sqlBigInt(delVer);
    if (type === 'settings') {
      return this.write(sql`delete from sync_state where name = ${key}
        and (${v} = 0 or (case when jsonb_typeof(value->'ver') = 'number' then (value->>'ver')::bigint else 0 end) <= ${v})
        returning 1 as n`);
    }
    const runDelete = async (): Promise<number> => {
      if (type === 'collab') {
        if (this.noCollabTable) return 0;
        try {
          const rows = asRows<{ key: string; ver: unknown }>(await this.db.execute(
            this.noVerColumn
              ? sql`delete from collabs where key = ${key} returning key, ${v} as ver`
              : sql`delete from collabs where key = ${key} and (${v} = 0 or ver <= ${v}) returning key, greatest(ver, ${v}) as ver`,
          ));
          if (rows.length) await this.recordTombstones(rows.map((r) => ({ entity_type: 'collab', entity_key: r.key, topic_key: null, ver: verOf(r.ver) })));
          return rows.length;
        } catch (e) {
          if (!missingTable(e)) throw e;
          this.noCollabTable = true;
          this.logger.warn('collabs 表还没建：协作条目先跳过');
          return 0;
        }
      }
      if (type === 'topic') {
        // 删除话题时在同一条 CTE 中一并删除该话题的 turns 与 questions，避免留下孤儿轮次，并同步写入墓碑；
        // 保留管家与仍在册专项负责人的保护守卫，同时按 delVer 阻止旧扫描误删刚被唤醒的新版本话题。
        const rows = asRows<TombstoneRow>(await this.db.execute(
          this.noVerColumn
            ? sql`with del_topic as (
                delete from topics where key = ${key}
                  and coalesce(data->>'kind', '') <> 'butler'
                  and (
                    coalesce(data->>'kind', '') <> 'lead'
                    or not exists (select 1 from projects p where p.key = topics.project_key or p.data->>'lead_topic_key' = topics.key)
                  )
                returning key, ${v} as ver
              ), del_turns as (
                delete from turns where topic_key in (select key from del_topic)
                returning key, topic_key
              ), del_questions as (
                delete from questions where topic_key in (select key from del_topic)
                returning key, topic_key
              )
              select 'topic'::text as entity_type, key as entity_key, key as topic_key, ver from del_topic
              union all
              select 'turn'::text as entity_type, key as entity_key, topic_key, ${v} as ver from del_turns
              union all
              select 'question'::text as entity_type, key as entity_key, topic_key, ${v} as ver from del_questions`
            : sql`with del_topic as (
                delete from topics where key = ${key}
                  and (${v} = 0 or ver <= ${v})
                  and coalesce(data->>'kind', '') <> 'butler'
                  and (
                    coalesce(data->>'kind', '') <> 'lead'
                    or not exists (select 1 from projects p where p.key = topics.project_key or p.data->>'lead_topic_key' = topics.key)
                  )
                returning key, greatest(ver, ${v}) as ver
              ), del_turns as (
                delete from turns where topic_key in (select key from del_topic)
                returning key, topic_key, ver
              ), del_questions as (
                delete from questions where topic_key in (select key from del_topic)
                returning key, topic_key, ver
              )
              select 'topic'::text as entity_type, key as entity_key, key as topic_key, ver from del_topic
              union all
              select 'turn'::text as entity_type, key as entity_key, topic_key, greatest(ver, ${v}) as ver from del_turns
              union all
              select 'question'::text as entity_type, key as entity_key, topic_key, greatest(ver, ${v}) as ver from del_questions`,
        ));
        const topicRemoved: number = rows.filter((r) => r.entity_type === 'topic').length;
        if (rows.length) await this.recordTombstones(rows);
        return topicRemoved;
      }
      if (type === 'project') {
        const rows = asRows<{ key: string; ver: unknown }>(await this.db.execute(
          this.noVerColumn
            ? sql`delete from projects where key = ${key} returning key, ${v} as ver`
            : sql`delete from projects where key = ${key} and (${v} = 0 or ver <= ${v}) returning key, greatest(ver, ${v}) as ver`,
        ));
        if (rows.length) await this.recordTombstones(rows.map((r) => ({ entity_type: 'project', entity_key: r.key, topic_key: null, ver: verOf(r.ver) })));
        return rows.length;
      }
      if (type === 'turn') {
        const rows = asRows<{ key: string; topic_key: string; ver: unknown }>(await this.db.execute(
          this.noVerColumn
            ? sql`delete from turns where key = ${key} returning key, topic_key, ${v} as ver`
            : sql`delete from turns where key = ${key} and (${v} = 0 or ver <= ${v}) returning key, topic_key, greatest(ver, ${v}) as ver`,
        ));
        if (rows.length) await this.recordTombstones(rows.map((r) => ({ entity_type: 'turn', entity_key: r.key, topic_key: r.topic_key, ver: verOf(r.ver) })));
        return rows.length;
      }
      const rows = asRows<{ key: string; topic_key: string; ver: unknown }>(await this.db.execute(
        this.noVerColumn
          ? sql`delete from questions where key = ${key} returning key, topic_key, ${v} as ver`
          : sql`delete from questions where key = ${key} and (${v} = 0 or ver <= ${v}) returning key, topic_key, greatest(ver, ${v}) as ver`,
      ));
      if (rows.length) await this.recordTombstones(rows.map((r) => ({ entity_type: 'question', entity_key: r.key, topic_key: r.topic_key, ver: verOf(r.ver) })));
      return rows.length;
    };
    try {
      return await runDelete();
    } catch (e) {
      if (!this.noVerColumn && missingColumn(e)) {
        this.markNoVerColumn();
        return runDelete();
      }
      throw e;
    }
  }

  /**
   * 推送之后记一下（K1，T1082）：快照变了（snap）或欠着一次加一（pendingBump）就一条语句同时写 last_sync 和 data_rev 加一；
   * 只是写了快照以外的东西（changed）只写 last_sync；什么都没写进库（空批、rev 都没变）时，这个进程 SYNCED_EMPTY_MS 内只写一次 last_sync
   * （以前每推一次都写，页面的 synced_at 跟着变）。data_rev 是 {n, base}：n 每次加一，base 是这一行第一次建的时刻。
   * 页面看到的版本串另外带最近改动的时刻（workbench.rev.ts），这里漏加一次也不会让页面一直拿到 unchanged
   */
  private async touchSynced(changed: boolean, snap: boolean, node = ''): Promise<void> {
    try {
      await this.touchSyncedOnce(changed, snap || (!node && this.pendingBump), node);
    } catch (e) {
      if (!node && snap) this.pendingBump = true;
      throw e;
    }
  }

  private async touchSyncedOnce(changed: boolean, snap: boolean, node = ''): Promise<void> {
    const now: number = Date.now();
    const at: string = JSON.stringify({ at: new Date(now).toISOString() });
    const lastSyncName: string = nodeStateName('last_sync', node);
    const dataRevName: string = nodeStateName('data_rev', node);
    if (snap) {
      const init: string = JSON.stringify({ n: 1, base: now.toString(36) });
      await this.db.execute(sql`insert into sync_state(name, value)
          values (${lastSyncName}, ${at}::jsonb), (${dataRevName}, ${init}::jsonb)
        on conflict (name) do update set value = case when sync_state.name = ${dataRevName}
            then jsonb_build_object(
              'n', (case when jsonb_typeof(sync_state.value->'n') = 'number' then (sync_state.value->>'n')::bigint else 0 end) + 1,
              'base', coalesce(sync_state.value->>'base', excluded.value->>'base'))
            else excluded.value end,
          _updated_at = now()`);
      if (!node) {
        this.lastSyncWrite = now;
        this.pendingBump = false;
      }
      return;
    }
    if (node || changed || now - this.lastSyncWrite >= SYNCED_EMPTY_MS) {
      await this.db.execute(sql`insert into sync_state(name, value) values (${lastSyncName}, ${at}::jsonb)
        on conflict (name) do update set value = excluded.value, _updated_at = now()`);
      if (!node) this.lastSyncWrite = now;
    }
  }

  /** T188：游标以下有限回查窗口（覆盖双连接并发下低序号晚提交事务，同时避免无限回扫历史未清理行） */
  static readonly INBOX_LOOKBACK_SEQ = 512;

  /**
   * 取发件箱。waitMs 不是 null（Covey 带了 wait）：没有新操作就挂着，每 200 毫秒查一次库（同进程里 POST /api/outbox 写入会提前叫醒），
   * 最多等 waitMs 毫秒，有了马上返回；响应里带 waited: true，Covey 靠它认出这个服务端支持 wait。不带 wait 时和以前完全一样。
   * K6（T1082）：skip 不是 null（Covey 带了 skip）：这几个 seq（Covey 已经取走、还没回执的）不再返回，响应带 skipping: true。
   * T188：lookback 为 true 且 after > 0 时，在 state='new' 中有限回查 (after - INBOX_LOOKBACK_SEQ, after] 之间晚提交的未确认操作，继续复用 skip 排除在途。
   * 每次都带 max_seq（发件表现在最大的 seq，空表是 0）：换过库、恢复过旧备份后 Covey 记着的 after 会比它大，靠它发现并从头取。
   */
  async inbox(
    after: number,
    limit: number,
    waitMs: number | null = null,
    aborted: () => boolean = () => false,
    skip: number[] | null = null,
    node = '',
    lookback = false,
  ): Promise<InboxResponse> {
    const { top: rowsTop, ...got } = await this.inboxRows(after, limit, waitMs, aborted, skip ?? [], node, lookback);
    // 取完再给最大 seq：它不会比这次给出去的小。Covey 的 after 比它还大说明这个库重建过或从旧备份恢复过，Covey 据此从头取。
    // 取到发件时它跟着那条查询一起回来（rowsTop），不再为每次取件多查一次库；什么也没给出（等满了、没有新操作）才另查
    const top = rowsTop !== undefined
      ? rowsTop
      : asRows<{ n: string | number | null }>(await this.db.execute(sql`select max(seq) as n from outbox where coalesce(payload->>'_node', '') = ${node}`))[0]?.n;
    const withTop: InboxResponse = { ...got, max_seq: top === null || top === undefined ? 0 : Number(top) };
    return skip === null ? withTop : { ...withTop, skipping: true };
  }

  /** 取件那条查询；取到发件时每行顺带表里最大的 seq（top），拿掉后才给 Covey */
  private async inboxRows(
    after: number,
    limit: number,
    waitMs: number | null,
    aborted: () => boolean,
    skip: number[],
    node = '',
    lookback = false,
  ): Promise<InboxResponse & { top?: number }> {
    const seqFloor: number = lookback && after > 0 ? Math.max(0, after - WorkbenchSyncService.INBOX_LOOKBACK_SEQ) : after;
    const skipped = skip.length ? sql` and seq not in (${sql.join(skip.map((n: number) => sql`${n}`), sql`, `)})` : sql``;
    let top: number | undefined;
    const fetchRows = async (): Promise<OutboxRow[]> => {
      const res = await this.db.execute(
        sql`select seq::int as seq, op_id, kind, topic_key, project_key, (payload - '_node') as payload, _created_at as created_at,
            (select coalesce(max(seq), 0) from outbox where coalesce(payload->>'_node', '') = ${node})::bigint as top
          from outbox where state = 'new' and coalesce(payload->>'_node', '') = ${node} and seq > ${seqFloor}${skipped} order by seq asc limit ${limit}`,
      );
      const rows = asRows<OutboxRow & { top?: string | number | null }>(res);
      top = rows.length ? Number(rows[0].top) : undefined;
      return rows.map(({ top: _top, ...row }) => row as OutboxRow);
    };
    if (waitMs === null) {
      const items: OutboxRow[] = await fetchRows();
      return { items, top };
    }
    let latest: OutboxRow[] = [];
    const res = await waitForResult<OutboxRow[]>(
      'inbox',
      waitMs,
      INBOX_STEP_MS,
      async () => {
        latest = await fetchRows();
        return latest.length ? latest : null;
      },
      () => latest,
      aborted,
    );
    return { items: res.value, waited: res.waited, top: res.value.length ? top : undefined };
  }

  /**
   * 回执。K5（T1082）：带了 items 时先把它们写进库（同 upsert，最多 ACK_ITEMS_MAX 条、ACK_ITEMS_MAX_BYTES 字节），再记回执、叫醒
   * 挂着等回执的页面：页面拿到 done 时这次操作改到的数据已经在库里。发件 payload 里记下 _patched（这些条目的 type、key 和新的 data_rev），
   * GET /api/outbox/:opId 带给页面。条目超限、形状不对或写库出错时一条不写（或写到出错为止），回执照记，响应带 items_error。
   */
  async ack(body: SyncAckRequest, node = ''): Promise<SyncAckResponse> {
    const results: AckResult[] = arr<AckResult>(body?.results);
    for (const r of results) {
      if (r?.state !== 'done' && r?.state !== 'failed') {
        throw new BadRequestException('state 只能是 done 或 failed');
      }
    }
    let itemsUpserted: number | undefined;
    let itemsError: string | undefined;
    let patched: { items: SyncRef[]; data_rev?: string } | null = null;
    if (body?.items !== undefined) {
      const rawItems: SyncItem[] = arr<SyncItem>(body.items);
      itemsError = this.ackItemsError(body.items, rawItems);
      const items: SyncItem[] = itemsError ? [] : this.scopeItems(rawItems, node);
      if (!itemsError && items.length) {
        try {
          let wrote: Wrote;
          try {
            wrote = await this.writeItems(items);
          } catch (e) {
            if (!node) this.pendingBump = true;
            throw e;
          }
          itemsUpserted = wrote.n;
          await this.touchSynced(wrote.n > 0, wrote.snap, node);
          // 写完这些条目以后的快照版本（和 GET /api/snapshot 的 data_rev 同一种写法）
          const rev: string = node ? '' : (await readRev(this.db)).rev;
          patched = { items: rawItems.map((it: SyncItem) => ({ type: it.type, key: it.key })), ...(rev ? { data_rev: rev } : {}) };
        } catch (e) {
          itemsError = `写条目出错：${(e as Error)?.message || String(e)}`.slice(0, 300);
          this.logger.warn(`回执随带的 ${items.length} 条没写完：${itemsError}`);
        }
      } else if (!itemsError) itemsUpserted = 0;
    }
    let updated = 0;
    let hasData = false;
    if (results.length) {
      // v88：产物内容按页面收的样子先过一遍（文本按 UTF-8 字节限 ARTIFACT_TEXT_MAX_BYTES）；过不了的回执改成 failed 并说明，不给页面一个没内容的 done。
      // v93：聊天区 AI 辅助的结果同样先过 imAssistResultOf，库里存理过的
      // v91：Covey 在每条回执里带上发件的 kind，说了不是这两种的不用再查库核对；旧 Covey 不带，照旧查
      const withData: string[] = results
        .filter((r: AckResult) => r.data !== undefined && r.data !== null && (r.kind === undefined || CHECKED_DATA_KINDS.includes(r.kind)))
        .map((r: AckResult) => str(r.op_id));
      const checkedKinds = new Map<string, string>(withData.length
        ? asRows<{ op_id: string; kind: string }>(await this.db.execute(sql`select op_id, kind from outbox where kind in ('artifact_fetch', 'im_assist')
            and op_id in (${sql.join(withData.map((x: string) => sql`${x}`), sql`, `)})`)).map((x: { op_id: string; kind: string }): [string, string] => [x.op_id, x.kind])
        : []);
      const prepared = results.map((r: AckResult) => {
        let data: Record<string, unknown> | null = null;
        let state: 'done' | 'failed' = r.state;
        let message: string = str(r.message);
        if (r.data !== undefined && r.data !== null) {
          if (typeof r.data === 'object' && !Array.isArray(r.data)) {
            const rawObj = r.data as Record<string, unknown>;
            const bytes: number = Buffer.byteLength(JSON.stringify(rawObj), 'utf8');
            const checkedKind: string | undefined = checkedKinds.get(str(r.op_id));
            if (bytes <= ACK_DATA_MAX_BYTES && checkedKind === 'artifact_fetch' && !artifactFetchResultOf(rawObj)) {
              const kind: string = str(rawObj.kind);
              const textBytes: number = kind === 'text' ? Buffer.byteLength(str(rawObj.text), 'utf8') : 0;
              this.logger.warn(`回执 ${str(r.op_id)} 的产物内容不合约定（kind=${kind.slice(0, 16)}，文本 ${textBytes} 字节），置为 failed`);
              state = 'failed';
              message = textBytes > ARTIFACT_TEXT_MAX_BYTES
                ? `这个文件的文本超过网页一次能显示的 ${ARTIFACT_TEXT_MAX_BYTES / 1024} KB，请在飞书云空间打开`
                : '产物内容格式不对，没能显示，请在飞书云空间打开';
            } else if (bytes <= ACK_DATA_MAX_BYTES && checkedKind === 'im_assist') {
              const assist = imAssistResultOf(rawObj);
              if (assist) {
                data = assist as unknown as Record<string, unknown>;
              } else {
                this.logger.warn(`回执 ${str(r.op_id)} 的 AI 辅助结果不合约定（ok=${String(rawObj.ok).slice(0, 8)}，mode=${str(rawObj.mode).slice(0, 16)}），置为 failed`);
                state = 'failed';
                message = 'AI 辅助的结果格式不对，没能显示，请稍后再试';
              }
            } else if (bytes <= ACK_DATA_MAX_BYTES) {
              if (Array.isArray(rawObj.steps) && rawObj.steps.length > STEPS_FETCH_MAX_ACK) {
                const clipped = stepsFetchResultOf(rawObj);
                data = (clipped ?? rawObj) as unknown as Record<string, unknown>;
                if (clipped?.notice) message = clipped.notice;
              } else {
                data = rawObj;
              }
            } else {
              const windowed = windowStepsPayload(rawObj, ACK_DATA_MAX_BYTES);
              if (windowed) {
                this.logger.warn(
                  `回执 ${str(r.op_id)} 的步骤 data 超过 ${ACK_DATA_MAX_BYTES} 字节（${bytes}），已截断保留最近 ${windowed.data.steps.length}/${windowed.data.total_steps} 步`,
                );
                data = windowed.data as unknown as Record<string, unknown>;
                message = windowed.message;
              } else {
                this.logger.warn(`回执 ${str(r.op_id)} 的 data 超过 ${ACK_DATA_MAX_BYTES} 字节（${bytes}），置为 failed`);
                state = 'failed';
                message = '回执数据超过单次传输上限，请缩小查询范围后重试';
              }
            }
          } else {
            this.logger.warn(`回执 ${str(r.op_id)} 的 data 不是对象，置为 failed`);
            state = 'failed';
            message = '回执数据格式异常，请稍后重试';
          }
        }
        if (data) hasData = true;
        return { op_id: str(r.op_id), state, message, data };
      });
      const rows: string = JSON.stringify(prepared);
      const patchedExpr = patched ? sql` || jsonb_build_object('_patched', ${JSON.stringify(patched)}::jsonb)` : sql``;
      const dataExpr = hasData ? sql` || case when x.data is not null then jsonb_build_object('_data', x.data) else '{}'::jsonb end` : sql``;
      // v80/v82：敏感插件载荷在回执事务内即时擦除；note_op:save 与带 append_markdown 的 doc_sync 压成摘要，避免正文长期滞留发件表。
      // v93：im_assist 带的是别人的聊天原文，回执后只留 mode 和消息条数
      const basePayload = sql`case
        when outbox.kind = 'plugin_op' and outbox.payload->>'action' = 'secret_set'
          then jsonb_build_object('action', 'secret_set', 'plugin_id', coalesce(outbox.payload->>'plugin_id', ''), 'name', coalesce(outbox.payload->>'name', ''), 'scrubbed', true)
        when outbox.kind = 'plugin_op' and outbox.payload->>'action' = 'auth_submit'
          then case
            when coalesce(outbox.payload->>'track_id', '') <> ''
              then jsonb_build_object('action', 'auth_submit', 'plugin_id', coalesce(outbox.payload->>'plugin_id', ''), 'track_id', outbox.payload->>'track_id', 'scrubbed', true)
            else jsonb_build_object('action', 'auth_submit', 'plugin_id', coalesce(outbox.payload->>'plugin_id', ''), 'scrubbed', true)
          end
        when outbox.kind = 'note_op' and outbox.payload->>'action' = 'save'
          then jsonb_build_object(
            'action', 'save',
            'scope', coalesce(outbox.payload->>'scope', ''),
            'bytes', octet_length(coalesce(outbox.payload->>'markdown', '')),
            'base_rev', coalesce(outbox.payload->>'base_rev', ''),
            'force', (coalesce(outbox.payload->>'force', 'false') = 'true'),
            'compacted', true
          )
        when outbox.kind = 'note_op' and outbox.payload->>'action' = 'doc_append_excerpt'
          then jsonb_build_object(
            'action', 'doc_append_excerpt',
            'scope', coalesce(outbox.payload->>'scope', ''),
            'excerpt_bytes', octet_length(coalesce(outbox.payload->>'excerpt', '')),
            'compacted', true
          )
        when outbox.kind = 'note_op' and outbox.payload->>'action' = 'doc_sync' and outbox.payload ? 'append_markdown'
          then jsonb_build_object(
            'action', 'doc_sync',
            'scope', coalesce(outbox.payload->>'scope', ''),
            'sync_mode', coalesce(outbox.payload->>'sync_mode', 'append'),
            'append_bytes', octet_length(coalesce(outbox.payload->>'append_markdown', '')),
            'compacted', true
          )
        when outbox.kind = 'im_assist'
          then jsonb_build_object(
            'mode', coalesce(outbox.payload->>'mode', ''),
            'message_count', case when jsonb_typeof(outbox.payload->'messages') = 'array' then jsonb_array_length(outbox.payload->'messages') else 0 end
          )
        else outbox.payload
      end`;
      updated = await this.write(sql`update outbox set state = x.state, message = x.message, acked_at = now(), _updated_at = now(),
          payload = (${basePayload})${patchedExpr}${dataExpr}
        from jsonb_to_recordset(${rows}::jsonb) as x(op_id text, state text, message text, data jsonb)
        where outbox.op_id = x.op_id and outbox.state = 'new'
          and coalesce(outbox.payload->>'_node', '') = ${node}
        returning 1 as n`);
    }
    // 叫醒挂着等这条回执的浏览器请求（GET /api/outbox/:opId?wait=）
    if (updated > 0) {
      wake('ack');
      void this.maybeCleanNoteSaveOutbox();
    }
    if (hasData && updated > 0) {
      void this.maybeCleanStepsData();
      void this.maybeCleanPluginSensitiveData();
      void this.maybeCleanReadOutbox();
    }
    return {
      ok: true,
      updated,
      ...(itemsUpserted !== undefined ? { items_upserted: itemsUpserted } : {}),
      ...(itemsError ? { items_error: itemsError } : {}),
    };
  }

  /** v70/v80/v82/v88：异步节流清理 10 分钟前已消费的按需回包（ON_DEMAND_KINDS）._data，避免大回包长期滞留库中 */
  private async maybeCleanStepsData(): Promise<void> {
    const now: number = Date.now();
    if (this.cleaningStepsData || now - this.lastStepsClean < STEPS_DATA_CLEAN_MS) return;
    this.cleaningStepsData = true;
    this.lastStepsClean = now;
    try {
      await this.db.execute(sql`update outbox set payload = payload - '_data'
        where kind in ${ON_DEMAND_KINDS_SQL} and payload->'_data' is not null and acked_at < now() - interval '10 minutes'`);
    } catch (e: unknown) {
      this.logger.warn(`清理过期按需回包缓存失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.cleaningStepsData = false;
    }
  }

  /** v80：异步节流强擦 60 秒前的敏感插件回包（auth_* 与 secret_set 的 _data），确保库中不留登录票据与二维码点阵 */
  private async maybeCleanPluginSensitiveData(): Promise<void> {
    const now: number = Date.now();
    if (this.cleaningPluginSensitive || now - this.lastPluginSensitiveClean < PLUGIN_SENSITIVE_CLEAN_MS) return;
    this.cleaningPluginSensitive = true;
    this.lastPluginSensitiveClean = now;
    try {
      await this.db.execute(sql`update outbox set payload = payload - '_data'
        where kind = 'plugin_op'
          and payload->>'action' in ('auth_start', 'auth_poll', 'auth_submit', 'secret_set')
          and payload->'_data' is not null
          and acked_at < now() - interval '60 seconds'`);
    } catch (e: unknown) {
      this.logger.warn(`清理过期敏感插件回包失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.cleaningPluginSensitive = false;
    }
  }

  /** v76：异步节流清理超过保留窗（7 天）的旧删除墓碑，控制墓碑表体积有界 */
  private async maybeCleanTombstones(): Promise<void> {
    if (this.noTombstoneTable) return;
    const now: number = Date.now();
    if (this.cleaningTombstones || now - this.lastTombstoneClean < TOMBSTONE_CLEAN_MS) return;
    this.cleaningTombstones = true;
    this.lastTombstoneClean = now;
    try {
      await this.db.execute(sql`delete from sync_tombstones where deleted_at < now() - make_interval(days => ${TOMBSTONE_KEEP_DAYS})`);
    } catch (e: unknown) {
      if (missingTable(e)) {
        this.noTombstoneTable = true;
        return;
      }
      this.logger.warn(`清理过期删除墓碑失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.cleaningTombstones = false;
    }
  }

  /**
   * 异步节流删掉只读发件的旧行（只读 plugin_op、v93 起还有 im_assist）：回执带的结果 10 分钟后已清掉，页面不会再按 op_id 问，
   * 留着只会让发件表越来越大。写操作（发消息、标已读等）的行照旧保留；一次最多删 READ_OUTBOX_CLEAN_BATCH 行，保留最大 seq 防 max_seq 回退。
   */
  private async maybeCleanReadOutbox(): Promise<void> {
    const now: number = Date.now();
    if (this.cleaningReadOutbox || now - this.lastReadOutboxClean < READ_OUTBOX_CLEAN_MS) return;
    this.cleaningReadOutbox = true;
    this.lastReadOutboxClean = now;
    const actions = sql.join(PLUGIN_READ_ACTIONS.map((a: string) => sql`${a}`), sql`, `);
    try {
      await this.db.execute(sql`delete from outbox where seq in (
          select seq from outbox
          where ((kind = 'plugin_op' and payload->>'action' in (${actions})) or kind = 'im_assist')
            and state in ('done', 'failed')
            and payload->'_data' is null
            and acked_at < now() - interval '15 minutes'
            and seq < (select coalesce(max(seq), 0) from outbox)
          limit ${READ_OUTBOX_CLEAN_BATCH})`);
    } catch (e: unknown) {
      this.logger.warn(`清理过期只读发件行失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.cleaningReadOutbox = false;
    }
  }

  /** v82：异步节流清理超过 24 小时且已回执无 _data 的 note_op:save 旧行（保留最大 seq 防 max_seq 回退） */
  private async maybeCleanNoteSaveOutbox(): Promise<void> {
    const now: number = Date.now();
    if (this.cleaningNoteSaveOutbox || now - this.lastNoteSaveOutboxClean < NOTE_SAVE_OUTBOX_CLEAN_MS) return;
    this.cleaningNoteSaveOutbox = true;
    this.lastNoteSaveOutboxClean = now;
    try {
      await this.db.execute(sql`delete from outbox
        where kind = 'note_op'
          and state in ('done', 'failed')
          and payload->>'action' = 'save'
          and payload->'_data' is null
          and acked_at < now() - interval '24 hours'
          and seq < (select coalesce(max(seq), 0) from outbox)`);
    } catch (e: unknown) {
      this.logger.warn(`清理过期笔记保存发件行失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.cleaningNoteSaveOutbox = false;
    }
  }

  /** 轮次落库后同步刷新对应话题的 latest_summary 轻摘要（不动 _updated_at，不扰动增量游标） */
  private async refreshTopicsLatestSummary(topicKeys: string[]): Promise<void> {
    if (this.noLatestSummaryColumn || !topicKeys.length) return;
    const uniq: string[] = [...new Set(topicKeys.filter(Boolean))];
    if (!uniq.length) return;
    try {
      await this.db.execute(sql`with keys as (
          select distinct k as key from jsonb_array_elements_text(${JSON.stringify(uniq)}::jsonb) k
        ), calc as (
          select t.key, coalesce(l.summary, '{}'::jsonb) as summary
          from keys t
          left join lateral (
            select jsonb_build_object(
              'body', left((coalesce(nullif(u.data->>'display', ''), u.body) || ''), 160),
              'role', u.role,
              'status', u.status,
              'key', u.key,
              'job_id', u.data->>'job_id'
            ) as summary
            from turns u
            where u.key = (
              select w.key from turns w
              where w.topic_key = t.key
                and (w.role <> 'event' or coalesce(w.data->'collab'->>'role', '') <> 'helper')
              order by w.seq desc,
                coalesce(case when jsonb_typeof(w.data->'track') = 'number' then (w.data->>'track')::int end, 0) desc,
                coalesce(case when jsonb_typeof(w.data->'track_seq') = 'number' then (w.data->>'track_seq')::int end, 0) desc,
                w.key desc
              limit 1
            )
            limit 1
          ) l on true
        )
        update topics t set latest_summary = calc.summary
        from calc
        where t.key = calc.key and t.latest_summary is distinct from calc.summary`);
    } catch (e: unknown) {
      if (missingColumn(e)) {
        this.noLatestSummaryColumn = true;
        return;
      }
      this.logger.warn(`刷新 topics.latest_summary 失败：${(e as Error)?.message || String(e)}`);
    }
  }

  /** 线上 DDL 迁移后按批次懒回填历史 turns.room_at（清零后进程内停跑，不占平时查询开销） */
  private async maybeBackfillRoomAt(): Promise<void> {
    if (this.noRoomAtColumn || this.roomAtBackfilled || this.backfillingRoomAt) return;
    const now: number = Date.now();
    if (now - this.lastRoomAtBackfill < BACKFILL_STEP_MS) return;
    this.backfillingRoomAt = true;
    this.lastRoomAtBackfill = now;
    try {
      const filled: number = await backfillTurnsRoomAt(this.db, 1000);
      if (filled < 1000) this.roomAtBackfilled = true;
    } catch (e: unknown) {
      if (missingColumn(e)) {
        this.noRoomAtColumn = true;
        return;
      }
      this.logger.warn(`懒回填 turns.room_at 失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.backfillingRoomAt = false;
    }
  }

  /** 线上 DDL 迁移后按批次懒回填历史 topics.latest_summary（清零后进程内停跑） */
  private async maybeBackfillLatestSummary(): Promise<void> {
    if (this.noLatestSummaryColumn || this.latestSummaryBackfilled || this.backfillingLatestSummary) return;
    const now: number = Date.now();
    if (now - this.lastLatestSummaryBackfill < BACKFILL_STEP_MS) return;
    this.backfillingLatestSummary = true;
    this.lastLatestSummaryBackfill = now;
    try {
      const filled: number = await backfillTopicsLatestSummary(this.db, 200);
      if (filled < 200) this.latestSummaryBackfilled = true;
    } catch (e: unknown) {
      if (missingColumn(e)) {
        this.noLatestSummaryColumn = true;
        return;
      }
      this.logger.warn(`懒回填 topics.latest_summary 失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.backfillingLatestSummary = false;
    }
  }

  /** K5：回执随带的条目合不合规矩；不合返回原因（不抛：回执本身照记） */
  private ackItemsError(raw: unknown, items: SyncItem[]): string | undefined {
    if (!Array.isArray(raw)) return 'items 要是数组';
    if (items.length > ACK_ITEMS_MAX) return `items 最多 ${ACK_ITEMS_MAX} 条`;
    if (Buffer.byteLength(JSON.stringify(items), 'utf8') > ACK_ITEMS_MAX_BYTES) return `items 合计最多 ${ACK_ITEMS_MAX_BYTES} 字节`;
    try {
      checkItems(items);
    } catch (e) {
      return (e as Error).message;
    }
    return undefined;
  }
}
