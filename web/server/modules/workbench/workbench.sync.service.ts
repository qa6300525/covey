import { Injectable, Inject, BadRequestException, Logger, Optional } from '@nestjs/common';
import { DRIZZLE_DATABASE, type PostgresJsDatabase } from '@lark-apaas/fullstack-nestjs-core';
import { sql, type SQL } from 'drizzle-orm';
import {
  isSettingsKey,
  isSyncType,
  type InboxResponse,
  type SyncAckRequest,
  type SyncAckResponse,
  type SyncItem,
  type SyncUpsertRequest,
  type SyncUpsertResponse,
} from '@shared/api.interface';
import { arr, asRows, clipBody, missingTable, nodeStateName, num, obj, str } from './workbench.util';
import { WorkbenchWakeService } from './workbench.wake.service';
import { WorkbenchLiveService } from './workbench.live.service';

const MAX_ITEMS = 500;
const BATCH_ROWS = 50;
const OUTBOX_SWEEP_MS = 3600 * 1000;
const PREVIEW_MAX_CHARS = 600;

interface SqlExecutor {
  execute(query: SQL): Promise<unknown>;
}

interface TransactionalDb extends SqlExecutor {
  transaction?: <T>(fn: (tx: SqlExecutor) => Promise<T>) => Promise<T>;
}

/** 主节点之外的机器只收它自己的话题、轮次、问题，以及设置快照和要你处理（存成 settings@<机器>、asks@<机器>）；
 * 专项、协作、本周用量、整理建议、额度、登录只归主节点 */
const NODE_SETTINGS: readonly string[] = ['settings', 'asks'];

interface OutboxRow {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

interface LatestPreviewCache {
  seq: number;
  body: string;
  role: string;
  status: string;
  key: string;
  job_id: string | null;
  failure: unknown;
}

function syncSeqOf(it: SyncItem): number | null {
  const raw: unknown = it.sync_seq;
  return typeof raw === 'number' && Number.isFinite(raw) && raw >= 0 ? raw : null;
}

function withSyncSeq(d: Record<string, unknown>, seq: number | null): Record<string, unknown> {
  if (seq === null) {
    if ('_sync_seq' in d) delete d._sync_seq;
    return d;
  }
  return { ...d, _sync_seq: seq };
}

function buildPreviewFromTurn(key: string, d: Record<string, unknown>, body: string): LatestPreviewCache | null {
  const collab = obj(d.collab);
  if (str(collab.role) === 'helper') return null;
  const topicKey: string = str(d.topic_key);
  if (!topicKey || topicKey.startsWith('subagent:')) return null;
  const display: string = str(d.display);
  const shown: string = display || body;
  const trimmed: string = shown.length > PREVIEW_MAX_CHARS ? shown.slice(0, PREVIEW_MAX_CHARS) : shown;
  const jobRaw: string = str(d.job_id);
  return {
    seq: num(d.seq),
    body: trimmed,
    role: str(d.role, 'agent'),
    status: str(d.status, 'done'),
    key,
    job_id: jobRaw || null,
    failure: d.failure ?? null,
  };
}

/** 生成支持可选 _sync_seq 乱序防护的 ON CONFLICT 过滤条件（缺省 sync_seq 完全沿用现行 rev 比对） */
function seqGuardExpr(table: string): SQL {
  return sql.raw(
    `((not (excluded.data ? '_sync_seq')) or coalesce((${table}.data->>'_sync_seq')::double precision, -1) <= (excluded.data->>'_sync_seq')::double precision)`,
  );
}

/** Covey 一侧（/openapi）：推状态、取发件箱、回执 */
@Injectable()
export class WorkbenchSyncService {
  private readonly logger = new Logger(WorkbenchSyncService.name);
  /** 还没建 collabs 表时只记一次（协作条目跳过，别的照常收） */
  private noCollabTable = false;
  /** 妙搭模式没有登录表，第一次发现后不再查 */
  private noLoginTable = false;
  /** 进程生命周期内首次收到数据机推送时清一次旧库遗留的数据机管家、负责人和孤立轮次/问题 */
  private cleanedPeerSpecials = false;
  /** 上次清理历史终态 outbox 的时间 */
  private lastOutboxSweep = 0;

  constructor(
    @Inject(DRIZZLE_DATABASE) private readonly db: PostgresJsDatabase,
    @Optional() private readonly wake?: WorkbenchWakeService,
    @Optional() private readonly live?: WorkbenchLiveService,
  ) {}

  /** 幂等清理 c59f1d3a 之前残留的数据机管家、负责人及不属于数据机普通话题的孤立轮次与问题 */
  private async cleanupPeerSpecials(): Promise<void> {
    await this.db.execute(sql`delete from turns
      where coalesce(data->>'node', '') <> ''
        and not exists (
          select 1 from topics t
          where t.key = turns.topic_key
            and coalesce(t.data->>'node', '') = coalesce(turns.data->>'node', '')
            and coalesce(t.data->>'kind', '') not in ('butler', 'lead')
        )
        and not (
          turns.topic_key like 'subagent:%'
          and exists (
            select 1 from topics t
            where coalesce(t.data->>'node', '') = coalesce(turns.data->>'node', '')
              and coalesce(t.data->>'kind', '') not in ('butler', 'lead')
              and jsonb_typeof(t.data->'subagents') = 'array'
              and t.data->'subagents' @> jsonb_build_array(jsonb_build_object('thread_id', substr(turns.topic_key, 10)))
          )
        )`);
    await this.db.execute(sql`delete from questions
      where coalesce(data->>'node', '') <> ''
        and not exists (
          select 1 from topics t
          where t.key = questions.topic_key
            and coalesce(t.data->>'node', '') = coalesce(questions.data->>'node', '')
            and coalesce(t.data->>'kind', '') not in ('butler', 'lead')
        )`);
    await this.db.execute(sql`delete from topics
      where coalesce(data->>'node', '') <> ''
        and coalesce(data->>'kind', '') in ('butler', 'lead')`);
    this.cleanedPeerSpecials = true;
  }

  /** node：推数据的机器，主节点（老地址）是 '' */
  async upsert(body: SyncUpsertRequest, node = ''): Promise<SyncUpsertResponse> {
    const items: SyncItem[] = arr<SyncItem>(body?.items);
    const deleted = arr<{ type: string; key: string }>(body?.deleted);
    if (items.length + deleted.length > MAX_ITEMS) {
      throw new BadRequestException(`一批最多 ${MAX_ITEMS} 条`);
    }
    for (const it of items) {
      if (!isSyncType(str(it?.type)) || !str(it?.key)) {
        throw new BadRequestException('每条要有合法的 type 和 key');
      }
      if (it.type === 'settings' && !isSettingsKey(it.key)) throw new BadRequestException('settings 的 key 不受支持');
    }
    for (const d of deleted) {
      if (d?.type === 'settings' && !isSettingsKey(str(d.key))) throw new BadRequestException('settings 的 key 不受支持');
    }
    if (node && !this.cleanedPeerSpecials) {
      await this.cleanupPeerSpecials();
    }
    const validDeleted = deleted.filter(
      (d) => isSyncType(str(d?.type)) && str(d?.key) && (d.type !== 'settings' || isSettingsKey(d.key)),
    );
    const terminalMarks: Array<{ topicKey: string; seq: number; status: string }> = [];
    const result = await this.runTx(async (exec: SqlExecutor, inTx: boolean) => {
      // 同一批里稳定排好：先写 project、topic，再写 turn、question 等，免得新话题和它的第一轮同批到达（或轮次排在话题前面）时找不到所属话题
      const primary: SyncItem[] = items.filter((it: SyncItem) => it.type === 'project' || it.type === 'topic');
      const rest: SyncItem[] = items.filter((it: SyncItem) => it.type !== 'project' && it.type !== 'topic');
      let upserted = 0;
      const previewByTopic = new Map<string, LatestPreviewCache>();
      for (const group of [primary, rest]) {
        upserted += await this.upsertBatch(exec, group, node, inTx, previewByTopic, terminalMarks);
      }
      if (previewByTopic.size > 0) {
        await this.updateTopicPreviews(exec, previewByTopic, node);
      }
      const removed: number = await this.deleteBatch(exec, validDeleted, node, inTx);
      await this.touchSynced(exec, node);
      return { ok: true, upserted, skipped: items.length - upserted, deleted: removed };
    });
    // 严格在事务 COMMIT 之后、且仅对实际入库的 agent 终态轮（done/failed/stopped）清理热缓存，绝不被 owner(queued) 误杀
    if (this.live && terminalMarks.length > 0) {
      for (const m of terminalMarks) {
        this.live.markDone(m.topicKey, m.seq, m.status);
      }
    }
    return result;
  }

  private async runTx<T>(fn: (exec: SqlExecutor, inTx: boolean) => Promise<T>): Promise<T> {
    const tdb = this.db as unknown as TransactionalDb;
    if (typeof tdb.transaction === 'function') {
      return tdb.transaction((tx: SqlExecutor) => fn(tx, true));
    }
    return fn(this.db, false);
  }

  /** 批量校验副节点下 turn/question 的归属，彻底消除每条 1 次 SELECT 的 N+1 往返 */
  private async resolveOwnedPeerTopics(exec: SqlExecutor, list: SyncItem[], node: string): Promise<Set<string>> {
    const topicKeys = new Set<string>();
    const subagentIds = new Set<string>();
    for (const it of list) {
      const tk: string = str(obj(it.data).topic_key);
      if (!tk) continue;
      if (it.type === 'turn' && tk.startsWith('subagent:') && tk.length > 9) {
        subagentIds.add(tk.slice(9));
      } else {
        topicKeys.add(tk);
      }
    }
    const owned = new Set<string>();
    if (topicKeys.size > 0) {
      const keys = Array.from(topicKeys);
      const inList = sql.join(keys.map((k) => sql`${k}`), sql`, `);
      const res = await exec.execute(sql`select key from topics
        where key in (${inList})
          and coalesce(data->>'node', '') = ${node}
          and coalesce(data->>'kind', '') not in ('butler', 'lead')`);
      for (const r of asRows<{ key: string }>(res)) owned.add(r.key);
    }
    if (subagentIds.size > 0) {
      const ids = Array.from(subagentIds);
      const inIds = sql.join(ids.map((id) => sql`${id}`), sql`, `);
      const res = await exec.execute(sql`select distinct elem->>'thread_id' as tid
        from topics t, jsonb_array_elements(t.data->'subagents') as elem
        where coalesce(t.data->>'node', '') = ${node}
          and coalesce(t.data->>'kind', '') not in ('butler', 'lead')
          and jsonb_typeof(t.data->'subagents') = 'array'
          and elem->>'thread_id' in (${inIds})`);
      for (const r of asRows<{ tid: string }>(res)) {
        if (r.tid) owned.add(`subagent:${r.tid}`);
      }
    }
    return owned;
  }

  /** 主/副节点共用批量写入：按表分组、同批同 key 去重并用多行 VALUES 批量 UPSERT + 可选 sync_seq 乱序防护 */
  private async upsertBatch(
    exec: SqlExecutor,
    group: SyncItem[],
    node: string,
    inTx: boolean,
    previewByTopic: Map<string, LatestPreviewCache>,
    terminalMarks: Array<{ topicKey: string; seq: number; status: string }> = [],
  ): Promise<number> {
    if (!group.length) return 0;
    const byType = new Map<string, SyncItem[]>();
    for (const it of group) {
      if (node) {
        if (it.type === 'project' || it.type === 'collab' || it.type === 'login') continue;
        if (it.type === 'settings' && !NODE_SETTINGS.includes(it.key)) continue;
      }
      const list = byType.get(it.type) ?? [];
      list.push(it);
      byType.set(it.type, list);
    }
    let upserted = 0;
    const nodeFilter = (table: string): SQL => sql`coalesce(${sql.raw(table)}.data->>'node', '') = ${node}`;

    for (const [type, rawList] of byType) {
      if (type === 'settings' || type === 'login') {
        for (const it of rawList) upserted += await this.upsertOne(exec, it, node, inTx);
        continue;
      }
      // 副节点批量校验 turn/question 归属
      let filtered: SyncItem[] = rawList;
      if (node && type === 'topic') {
        filtered = rawList.filter((it) => {
          const kind: string = str(obj(it.data).kind);
          return kind !== 'butler' && kind !== 'lead';
        });
      } else if (node && (type === 'turn' || type === 'question')) {
        const owned = await this.resolveOwnedPeerTopics(exec, rawList, node);
        filtered = rawList.filter((it) => {
          const tk: string = str(obj(it.data).topic_key);
          return !!tk && owned.has(tk);
        });
      }
      if (!filtered.length) continue;

      // 同批出现重复 key 时按最后一条生效，避免 Postgres ON CONFLICT 同一语句多次命中同一行报错
      const dedup = new Map<string, SyncItem>();
      for (const it of filtered) dedup.set(it.key, it);
      const list: SyncItem[] = Array.from(dedup.values());

      for (let i = 0; i < list.length; i += BATCH_ROWS) {
        const part = list.slice(i, i + BATCH_ROWS);
        if (type === 'project') {
          const values = part.map((it) => {
            const d = withSyncSeq({ ...obj(it.data) }, syncSeqOf(it));
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.title)}, ${str(d.status, '在做')}, ${rev}, ${JSON.stringify(d)}::jsonb, ${num(d.updated_at)})`;
          });
          upserted += await this.write(exec, sql`insert into projects(key, title, status, rev, data, updated_at)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set title = excluded.title, status = excluded.status,
              rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where ${seqGuardExpr('projects')} and (projects.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`);
        } else if (type === 'topic') {
          const values = part.map((it) => {
            const d = withSyncSeq({ ...obj(it.data) }, syncSeqOf(it));
            delete d._latest_preview;
            if (node) d.node = node;
            else delete d.node;
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.project_key) || null}, ${typeof d.number === 'number' ? d.number : null},
              ${str(d.title)}, ${str(d.state, '空闲')}, ${d.unseen === true}, ${rev}, ${JSON.stringify(d)}::jsonb, ${num(d.updated_at)})`;
          });
          // 保留原行已缓存的 _latest_preview（如有），避免覆盖掉写时预览缓存
          const written = await exec.execute(sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
              title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
              data = case when topics.data ? '_latest_preview'
                then excluded.data || jsonb_build_object('_latest_preview', topics.data->'_latest_preview')
                else excluded.data end,
              updated_at = excluded.updated_at, _updated_at = now()
            where ${nodeFilter('topics')} and ${seqGuardExpr('topics')} and (topics.rev <> excluded.rev or excluded.rev = '')
            returning key`);
          // 旧包或其他节点的更新被拒绝时，不能按其 last_seq 裁掉新轮次。
          const accepted = new Set(asRows<{ key: string }>(written).map((row) => row.key));
          upserted += accepted.size;
          const trimPairs: Array<{ key: string; lastSeq: number; seq: number | null }> = [];
          for (const it of part) {
            if (!accepted.has(it.key)) continue;
            const d = obj(it.data);
            if (typeof d.last_seq === 'number' && Number.isFinite(d.last_seq) && d.last_seq >= 0) {
              trimPairs.push({ key: it.key, lastSeq: Math.floor(d.last_seq), seq: syncSeqOf(it) });
            }
          }
          if (trimPairs.length > 0) {
            const vals = trimPairs.map((p) => sql`(${p.key}::text, ${p.lastSeq}::integer, ${p.seq}::double precision)`);
            const deletedTurns = await exec.execute(sql`delete from turns t
              using (values ${sql.join(vals, sql`, `)}) as v(k, max_seq, sync_seq)
              where t.topic_key = v.k and t.seq > v.max_seq and coalesce(t.data->>'node', '') = ${node}
                and (v.sync_seq is null or coalesce((t.data->>'_sync_seq')::double precision, -1) <= v.sync_seq)
              returning t.topic_key`);
            const trimmedTopics = Array.from(new Set(asRows<{ topic_key: string }>(deletedTurns).map((r) => r.topic_key)));
            if (trimmedTopics.length > 0) {
              const inTrim = sql.join(trimmedTopics.map((k) => sql`${k}`), sql`, `);
              await exec.execute(sql`update topics set data = data - '_latest_preview' where key in (${inTrim}) and coalesce(data->>'node', '') = ${node}`);
            }
          }
        } else if (type === 'turn') {
          const values = part.map((it) => {
            const d = withSyncSeq({ ...obj(it.data) }, syncSeqOf(it));
            if (node) d.node = node;
            else delete d.node;
            const rev = str(it.rev);
            const body = clipBody(str(d.body));
            const preview = buildPreviewFromTurn(it.key, d, body);
            if (preview) {
              const tk = str(d.topic_key);
              const prev = previewByTopic.get(tk);
              if (!prev || preview.seq >= prev.seq) previewByTopic.set(tk, preview);
            }
            const rest = JSON.stringify({ ...d, body: undefined });
            return sql`(${it.key}::text, ${str(d.topic_key)}::text, ${num(d.seq)}::integer, ${str(d.role, 'agent')}::text, ${str(d.status, 'done')}::text, ${body}::text, ${rev}::text, ${rest}::jsonb)`;
          });
          // 跨批乱序护栏：INSERT 路径排除已被更新 topic.last_seq 裁掉的旧批次僵尸轮，避免删后重插
          const writtenTurns = await exec.execute(sql`with incoming(key, topic_key, seq, role, status, body, rev, data) as (
              values ${sql.join(values, sql`, `)}
            )
            insert into turns(key, topic_key, seq, role, status, body, rev, data)
            select v.key, v.topic_key, v.seq, v.role, v.status, v.body, v.rev, v.data
            from incoming v
            where not exists (
              select 1 from topics t
              where t.key = v.topic_key
                and coalesce(t.data->>'node', '') = ${node}
                and (t.data->>'last_seq') is not null
                and (t.data->>'last_seq')::integer < v.seq
                and (v.data->>'_sync_seq') is not null
                and coalesce((t.data->>'_sync_seq')::double precision, -1) > (v.data->>'_sync_seq')::double precision
            )
            on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
              role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
              data = excluded.data, _updated_at = now()
            where ${nodeFilter('turns')} and ${seqGuardExpr('turns')} and (turns.rev <> excluded.rev or excluded.rev = '')
            returning topic_key, seq, role, status`);
          const acceptedTurns = asRows<{ topic_key: string; seq: number; role: string; status: string }>(writtenTurns);
          upserted += acceptedTurns.length;
          for (const row of acceptedTurns) {
            if (row.role === 'agent' && row.seq > 0 && (row.status === 'done' || row.status === 'failed' || row.status === 'stopped')) {
              terminalMarks.push({ topicKey: row.topic_key, seq: row.seq, status: row.status });
            }
          }
        } else if (type === 'question') {
          const values = part.map((it) => {
            const d = withSyncSeq({ ...obj(it.data) }, syncSeqOf(it));
            if (node) d.node = node;
            else delete d.node;
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.topic_key)}, ${str(d.turn_key) || null}, ${str(d.state, 'open')}, ${rev}, ${JSON.stringify(d)}::jsonb)`;
          });
          upserted += await this.write(exec, sql`insert into questions(key, topic_key, turn_key, state, rev, data)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
              state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
            where ${nodeFilter('questions')} and ${seqGuardExpr('questions')} and (questions.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`);
        } else if (type === 'collab') {
          if (this.noCollabTable) continue;
          const values = part.map((it) => {
            const d = withSyncSeq({ ...obj(it.data) }, syncSeqOf(it));
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.integrator)}, ${str(d.state, 'open')}, ${rev}, ${JSON.stringify(d)}::jsonb, ${num(d.updated_at)})`;
          });
          upserted += await this.collabWrite(exec, sql`insert into collabs(key, integrator, state, rev, data, updated_at)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
              data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where ${seqGuardExpr('collabs')} and (collabs.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`, inTx);
        }
      }
    }
    return upserted;
  }

  /** 写时维护 topics.data._latest_preview（仅当新轮 seq >= 已缓存 seq 时更新），摘除 /api/snapshot 首段 TOAST LATERAL 解压 */
  private async updateTopicPreviews(exec: SqlExecutor, previews: Map<string, LatestPreviewCache>, node: string): Promise<void> {
    const entries = Array.from(previews.entries());
    for (let i = 0; i < entries.length; i += BATCH_ROWS) {
      const part = entries.slice(i, i + BATCH_ROWS);
      const vals = part.map(([topicKey, p]) => sql`(${topicKey}::text, ${p.seq}::integer, ${JSON.stringify(p)}::jsonb)`);
      await exec.execute(sql`update topics t
        set data = jsonb_set(t.data, '{_latest_preview}', v.preview, true)
        from (values ${sql.join(vals, sql`, `)}) as v(k, seq, preview)
        where t.key = v.k
          and coalesce(t.data->>'node', '') = ${node}
          and (
            not (t.data ? '_latest_preview')
            or coalesce((t.data->'_latest_preview'->>'seq')::integer, -1) <= v.seq
          )`);
    }
  }

  private async deleteBatch(exec: SqlExecutor, list: Array<{ type: string; key: string }>, node: string, inTx: boolean): Promise<number> {
    if (!list.length) return 0;
    const byType = new Map<string, string[]>();
    for (const d of list) {
      if (d.type === 'login') continue;
      if (node && (d.type === 'project' || d.type === 'collab')) continue;
      if (node && d.type === 'settings' && !NODE_SETTINGS.includes(d.key)) continue;
      const keys = byType.get(d.type) ?? [];
      keys.push(d.type === 'settings' ? nodeStateName(d.key, node) : d.key);
      byType.set(d.type, keys);
    }
    let removed = 0;
    const mine = sql`coalesce(data->>'node', '') = ${node}`;
    for (const [type, keys] of byType) {
      const uniq = Array.from(new Set(keys));
      const inList = sql.join(uniq.map((k) => sql`${k}`), sql`, `);
      if (type === 'collab') {
        removed += await this.collabWrite(exec, sql`delete from collabs where key in (${inList}) returning 1 as n`, inTx);
      } else if (type === 'project') {
        removed += await this.write(exec, sql`delete from projects where key in (${inList}) returning 1 as n`);
      } else if (type === 'topic') {
        removed += await this.write(exec, sql`delete from topics where key in (${inList}) and ${mine} returning 1 as n`);
      } else if (type === 'turn') {
        const res = await exec.execute(sql`delete from turns where key in (${inList}) and ${mine} returning topic_key`);
        const rows = asRows<{ topic_key: string }>(res);
        removed += rows.length;
        const touched = Array.from(new Set(rows.map((r) => r.topic_key).filter(Boolean)));
        if (touched.length > 0) {
          const inTouched = sql.join(touched.map((k) => sql`${k}`), sql`, `);
          await exec.execute(sql`update topics set data = data - '_latest_preview' where key in (${inTouched}) and ${mine}`);
        }
      } else if (type === 'settings') {
        removed += await this.write(exec, sql`delete from sync_state where name in (${inList}) returning 1 as n`);
      } else {
        removed += await this.write(exec, sql`delete from questions where key in (${inList}) and ${mine} returning 1 as n`);
      }
    }
    return removed;
  }

  /** 单条写入（仅用于 settings 与 login，或兜底调用）；按类型分支序列化，消除 turn.body 双重 JSON.stringify */
  private async upsertOne(exec: SqlExecutor, it: SyncItem, node: string, inTx: boolean): Promise<number> {
    const d: Record<string, unknown> = withSyncSeq({ ...obj(it.data) }, syncSeqOf(it));
    if (node) {
      if (it.type === 'settings') {
        if (!NODE_SETTINGS.includes(it.key)) return 0;
      } else if (it.type === 'topic') {
        const kind: string = str(d.kind);
        if (kind === 'butler' || kind === 'lead') return 0;
        d.node = node;
      } else if (it.type === 'turn' || it.type === 'question') {
        const topicKey: string = str(d.topic_key);
        if (!topicKey) return 0;
        const owned = await this.resolveOwnedPeerTopics(exec, [it], node);
        if (!owned.has(topicKey)) return 0;
        d.node = node;
      } else return 0;
    } else if (it.type === 'topic' || it.type === 'turn' || it.type === 'question') {
      delete d.node;
    }
    const rev: string = str(it.rev);
    switch (it.type) {
      case 'settings':
        return this.writeSettings(exec, nodeStateName(it.key, node), rev, d);
      case 'login':
        return this.loginDecide(exec, it.key, str(d.decision), inTx);
      case 'turn': {
        const body: string = clipBody(str(d.body));
        const rest: string = JSON.stringify({ ...d, body: undefined });
        return this.write(exec, sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
          values (${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${str(d.role, 'agent')},
            ${str(d.status, 'done')}, ${body}, ${rev}, ${rest}::jsonb)
          on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
            role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
            data = excluded.data, _updated_at = now()
          where coalesce(turns.data->>'node', '') = ${node} and ${seqGuardExpr('turns')} and (turns.rev <> excluded.rev or excluded.rev = '')
          returning 1 as n`);
      }
      default:
        return 0;
    }
  }

  /** 自托管（T653）：主人在飞书点了允许或拒绝。只改还没处理、没过期的请求；妙搭模式没有 login_requests 表，跳过不报错（同 collabs） */
  private async loginDecide(exec: SqlExecutor, id: string, decision: string, inTx: boolean): Promise<number> {
    if (decision !== 'approved' && decision !== 'denied') throw new BadRequestException('login 的 decision 只能是 approved 或 denied');
    if (this.noLoginTable) return 0;
    if (inTx) await exec.execute(sql`savepoint sp_login`);
    try {
      const n = await this.write(exec, sql`update login_requests set state = ${decision}, decided_at = now(), _updated_at = now()
        where id = ${id} and state = 'pending' and expires_at > now() returning 1 as n`);
      if (inTx) await exec.execute(sql`release savepoint sp_login`);
      return n;
    } catch (e) {
      if (inTx) await exec.execute(sql`rollback to savepoint sp_login`);
      if (!missingTable(e)) throw e;
      this.noLoginTable = true;
      this.logger.warn('login_requests 表不存在（不是自托管库）：login 条目跳过');
      return 0;
    }
  }

  /** collabs 表还没建（新网页先上、库还没迁）：这一条跳过、记一次日志，同一批别的条目照常写，Covey 那边不会整批重试 */
  private async collabWrite(exec: SqlExecutor, query: ReturnType<typeof sql>, inTx: boolean): Promise<number> {
    if (inTx) await exec.execute(sql`savepoint sp_collab`);
    try {
      const n = await this.write(exec, query);
      if (inTx) await exec.execute(sql`release savepoint sp_collab`);
      return n;
    } catch (e) {
      if (inTx) await exec.execute(sql`rollback to savepoint sp_collab`);
      if (!missingTable(e)) throw e;
      if (!this.noCollabTable) this.logger.warn('collabs 表还没建：协作条目先跳过（见 collabs.sql）');
      this.noCollabTable = true;
      return 0;
    }
  }

  /** v7 设置快照、v15 本周用量、v16 整理专项建议：一行放进 sync_state（name = key，只有 settings、usage 和 tidy），rev 相同跳过 */
  private async writeSettings(exec: SqlExecutor, name: string, rev: string, data: Record<string, unknown>): Promise<number> {
    const value: string = JSON.stringify({ rev, data, at: new Date().toISOString() });
    return this.write(exec, sql`insert into sync_state(name, value) values (${name}, ${value}::jsonb)
      on conflict (name) do update set value = excluded.value, _updated_at = now()
      where ${rev} = '' or sync_state.value->>'rev' is distinct from ${rev}
      returning 1 as n`);
  }

  private async write(exec: SqlExecutor, query: ReturnType<typeof sql>): Promise<number> {
    return asRows<{ n: number }>(await exec.execute(query)).length;
  }

  private async touchSynced(exec: SqlExecutor, node: string): Promise<void> {
    await exec.execute(
      sql`insert into sync_state(name, value) values (${nodeStateName('last_sync', node)}, ${JSON.stringify({ at: new Date().toISOString() })}::jsonb)
        on conflict (name) do update set value = excluded.value, _updated_at = now()`,
    );
  }

  /** 定期清理历史终态 outbox（file_preview 保留 1h、其余终态保留 14 天；永久豁免 3 条哨兵行） */
  private async maybeSweepOutbox(): Promise<void> {
    const now = Date.now();
    if (now - this.lastOutboxSweep < OUTBOX_SWEEP_MS) return;
    this.lastOutboxSweep = now;
    try {
      await this.db.execute(sql`delete from outbox
        where state in ('done', 'failed')
          and op_id not in ('web-archived-topics', 'web-topic-titles', 'web-seen-topics')
          and (
            (kind = 'terminal_ticket' and _updated_at < now() - interval '2 minutes')
            or (kind = 'file_preview' and _updated_at < now() - interval '1 hour')
            or _updated_at < now() - interval '14 days'
          )`);
    } catch {
      // 后台清理失败不影响主流程
    }
  }

  /** 游标以下有限回查窗口（覆盖双连接并发下低序号晚提交事务，同时避免无限回扫历史未清理行） */
  static readonly INBOX_LOOKBACK_SEQ = 512;
  static readonly INBOX_MAX_EXCLUDE = 256;

  /** node：来取的机器。一条操作归谁：对着话题的归话题所在的机器；不对着话题的（开新话题、改设置）看页面发时记的 _node，
   * 没记的归主节点。_node 只在库里，交给 Covey 前去掉。
   * opts.lookback 为真且 after > 0 时，在 state='new' 中有限回查 (after - INBOX_LOOKBACK_SEQ, after] 之间晚提交的未确认操作，
   * 并按 opts.excludeOpIds 排除当前在途操作，避免长轮询忙等。 */
  async inbox(
    after: number,
    limit: number,
    waitMs = 0,
    signal?: AbortSignal,
    node = '',
    opts?: { lookback?: boolean; excludeOpIds?: string[] },
  ): Promise<InboxResponse> {
    const seqFloor: number = opts?.lookback && after > 0 ? Math.max(0, after - WorkbenchSyncService.INBOX_LOOKBACK_SEQ) : after;
    const exclude: string[] = (opts?.excludeOpIds ?? [])
      .map((s: string) => s.trim())
      .filter((s: string) => s.length > 0 && s.length <= 64)
      .slice(0, WorkbenchSyncService.INBOX_MAX_EXCLUDE);
    const excludeClause = exclude.length
      ? sql` and o.op_id not in (${sql.join(exclude.map((id: string) => sql`${id}`), sql`, `)})`
      : sql``;
    const queryOnce = async (): Promise<OutboxRow[]> => {
      const res = await this.db.execute(
        sql`select o.seq::int as seq, o.op_id, o.kind, o.topic_key, o.project_key, o.payload - '_node' as payload,
            o._created_at as created_at
          from outbox o left join topics t on t.key = o.topic_key
          where o.state = 'new' and o.seq > ${seqFloor}
            and coalesce(nullif(t.data->>'node', ''), nullif(o.payload->>'_node', ''), '') = ${node}${excludeClause}
          order by o.seq asc limit ${limit}`,
      );
      return asRows<OutboxRow>(res);
    };
    let seenGen: number = this.wake?.generation() ?? 0;
    let items: OutboxRow[] = await queryOnce();
    const clampedWait: number = Math.min(Math.max(Math.floor(waitMs) || 0, 0), 10000);
    if (items.length > 0 || clampedWait <= 0) return { items };
    const deadline: number = Date.now() + clampedWait;
    let didWait = false;
    while (Date.now() < deadline && !signal?.aborted) {
      const slice: number = Math.min(this.wake ? this.wake.fallbackMs() : 400, deadline - Date.now());
      if (slice <= 0) break;
      didWait = true;
      if (this.wake) {
        // 被叫醒就马上查；没叫醒挂满 fallbackMs 才查一次兜底（PG NOTIFY 在线时 5s，否则 2s）
        seenGen = await this.wake.waitForInboxSince(seenGen, slice, signal);
      } else {
        await new Promise((r) => setTimeout(r, slice));
      }
      if (signal?.aborted) break;
      items = await queryOnce();
      if (items.length > 0) break;
    }
    return didWait ? { items, waited: true } : { items };
  }

  /** 批量 ACK：单条 UPDATE ... FROM (VALUES ...) 替代逐条串行 UPDATE，显著降低多操作回执锁持有与 DB RTT */
  async ack(body: SyncAckRequest, node = ''): Promise<SyncAckResponse> {
    const rows = arr<SyncAckRequest['results'][number]>(body?.results);
    for (const r of rows) {
      if (r?.state !== 'done' && r?.state !== 'failed') {
        throw new BadRequestException('state 只能是 done 或 failed');
      }
    }
    if (!rows.length) return { ok: true, updated: 0 };
    const dedup = new Map<string, { opId: string; state: 'done' | 'failed'; message: string }>();
    for (const r of rows) {
      const opId: string = str(r.op_id);
      if (!opId) continue;
      dedup.set(opId, { opId, state: r.state, message: str(r.message) });
    }
    const list = Array.from(dedup.values());
    if (!list.length) return { ok: true, updated: 0 };
    const acked: Array<{ opId: string; state: 'done' | 'failed'; message: string }> = [];
    await this.runTx(async (exec: SqlExecutor) => {
      for (let i = 0; i < list.length; i += BATCH_ROWS) {
        const part = list.slice(i, i + BATCH_ROWS);
        const vals = part.map((item) => sql`(${item.opId}::text, ${item.state}::text, ${item.message}::text)`);
        const res = await exec.execute(
          sql`update outbox o
            set state = v.state, message = v.message, acked_at = now(), _updated_at = now()
            from (values ${sql.join(vals, sql`, `)}) as v(op_id, state, message)
            where o.op_id = v.op_id and o.state = 'new'
              and coalesce(
                nullif((select t.data->>'node' from topics t where t.key = o.topic_key), ''),
                nullif(o.payload->>'_node', ''),
                ''
              ) = ${node}
            returning o.op_id, o.state, o.message`,
        );
        for (const r of asRows<{ op_id: string; state: 'done' | 'failed'; message: string }>(res)) {
          acked.push({ opId: r.op_id, state: r.state, message: r.message });
        }
      }
    });
    for (const item of acked) {
      this.wake?.notifyAck(item.opId, { state: item.state, message: item.message });
    }
    void this.maybeSweepOutbox();
    return { ok: true, updated: acked.length };
  }
}
