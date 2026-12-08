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
import { WAKE_FALLBACK_MS } from './workbench.wake.logic';

const MAX_ITEMS = 500;
const BATCH_ROWS = 50;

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

  constructor(
    @Inject(DRIZZLE_DATABASE) private readonly db: PostgresJsDatabase,
    @Optional() private readonly wake?: WorkbenchWakeService,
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
    return this.runTx(async (exec: SqlExecutor, inTx: boolean) => {
      // 同一批里稳定排好：先写 project、topic，再写 turn、question 等，免得新话题和它的第一轮同批到达（或轮次排在话题前面）时找不到所属话题
      const primary: SyncItem[] = items.filter((it: SyncItem) => it.type === 'project' || it.type === 'topic');
      const rest: SyncItem[] = items.filter((it: SyncItem) => it.type !== 'project' && it.type !== 'topic');
      let upserted = 0;
      for (const group of [primary, rest]) {
        if (!node) {
          upserted += await this.upsertMainBatch(exec, group, inTx);
        } else {
          for (const it of group) {
            upserted += await this.upsertOne(exec, it, node, inTx);
          }
        }
      }
      const removed: number = await this.deleteBatch(exec, validDeleted, node, inTx);
      await this.touchSynced(exec, node);
      return { ok: true, upserted, skipped: items.length - upserted, deleted: removed };
    });
  }

  private async runTx<T>(fn: (exec: SqlExecutor, inTx: boolean) => Promise<T>): Promise<T> {
    const tdb = this.db as unknown as TransactionalDb;
    if (typeof tdb.transaction === 'function') {
      return tdb.transaction((tx: SqlExecutor) => fn(tx, true));
    }
    return fn(this.db, false);
  }

  /** 主节点批量写入：按表分组、同批同 key 去重（保留最后一条）并用多行 VALUES 批量 UPSERT，大幅减少 SQL 往返与隐式事务 */
  private async upsertMainBatch(exec: SqlExecutor, group: SyncItem[], inTx: boolean): Promise<number> {
    if (!group.length) return 0;
    const byType = new Map<string, SyncItem[]>();
    for (const it of group) {
      const list = byType.get(it.type) ?? [];
      list.push(it);
      byType.set(it.type, list);
    }
    let upserted = 0;
    for (const [type, rawList] of byType) {
      if (type === 'settings' || type === 'login') {
        for (const it of rawList) upserted += await this.upsertOne(exec, it, '', inTx);
        continue;
      }
      // 同批出现重复 key 时按最后一条生效，避免 Postgres ON CONFLICT 同一语句多次命中同一行报错
      const dedup = new Map<string, SyncItem>();
      for (const it of rawList) dedup.set(it.key, it);
      const list: SyncItem[] = Array.from(dedup.values());
      for (let i = 0; i < list.length; i += BATCH_ROWS) {
        const part = list.slice(i, i + BATCH_ROWS);
        if (type === 'project') {
          const values = part.map((it) => {
            const d = obj(it.data);
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.title)}, ${str(d.status, '在做')}, ${rev}, ${JSON.stringify(d)}::jsonb, ${num(d.updated_at)})`;
          });
          upserted += await this.write(exec, sql`insert into projects(key, title, status, rev, data, updated_at)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set title = excluded.title, status = excluded.status,
              rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where projects.rev <> excluded.rev or excluded.rev = ''
            returning 1 as n`);
        } else if (type === 'topic') {
          for (const it of part) {
            const d = obj(it.data);
            if (typeof d.last_seq === 'number' && Number.isFinite(d.last_seq) && d.last_seq >= 0) {
              await exec.execute(sql`delete from turns where topic_key = ${it.key} and seq > ${Math.floor(d.last_seq)} and coalesce(data->>'node', '') = ''`);
            }
          }
          const values = part.map((it) => {
            const d = obj(it.data);
            delete d.node;
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.project_key) || null}, ${typeof d.number === 'number' ? d.number : null},
              ${str(d.title)}, ${str(d.state, '空闲')}, ${d.unseen === true}, ${rev}, ${JSON.stringify(d)}::jsonb, ${num(d.updated_at)})`;
          });
          upserted += await this.write(exec, sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
              title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
              data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where coalesce(topics.data->>'node', '') = '' and (topics.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`);
        } else if (type === 'turn') {
          const values = part.map((it) => {
            const d = obj(it.data);
            delete d.node;
            const rev = str(it.rev);
            const body = clipBody(str(d.body));
            const rest = JSON.stringify({ ...d, body: undefined });
            return sql`(${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${str(d.role, 'agent')}, ${str(d.status, 'done')}, ${body}, ${rev}, ${rest}::jsonb)`;
          });
          upserted += await this.write(exec, sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
              role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
              data = excluded.data, _updated_at = now()
            where coalesce(turns.data->>'node', '') = '' and (turns.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`);
        } else if (type === 'question') {
          const values = part.map((it) => {
            const d = obj(it.data);
            delete d.node;
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.topic_key)}, ${str(d.turn_key) || null}, ${str(d.state, 'open')}, ${rev}, ${JSON.stringify(d)}::jsonb)`;
          });
          upserted += await this.write(exec, sql`insert into questions(key, topic_key, turn_key, state, rev, data)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
              state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
            where coalesce(questions.data->>'node', '') = '' and (questions.rev <> excluded.rev or excluded.rev = '')
            returning 1 as n`);
        } else if (type === 'collab') {
          if (this.noCollabTable) continue;
          const values = part.map((it) => {
            const d = obj(it.data);
            const rev = str(it.rev);
            return sql`(${it.key}, ${str(d.integrator)}, ${str(d.state, 'open')}, ${rev}, ${JSON.stringify(d)}::jsonb, ${num(d.updated_at)})`;
          });
          upserted += await this.collabWrite(exec, sql`insert into collabs(key, integrator, state, rev, data, updated_at)
            values ${sql.join(values, sql`, `)}
            on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
              data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
            where collabs.rev <> excluded.rev or excluded.rev = ''
            returning 1 as n`, inTx);
        }
      }
    }
    return upserted;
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
        removed += await this.write(exec, sql`delete from turns where key in (${inList}) and ${mine} returning 1 as n`);
      } else if (type === 'settings') {
        removed += await this.write(exec, sql`delete from sync_state where name in (${inList}) returning 1 as n`);
      } else {
        removed += await this.write(exec, sql`delete from questions where key in (${inList}) and ${mine} returning 1 as n`);
      }
    }
    return removed;
  }

  /** 返回 1 表示写入，0 表示 rev 相同被跳过 */
  private async upsertOne(exec: SqlExecutor, it: SyncItem, node: string, inTx: boolean): Promise<number> {
    const d: Record<string, unknown> = obj(it.data);
    if (node) {
      // 别的机器：只收它自己的普通话题、轮次、问题（打上机器名，读和删都按它分开）和两种设置；
      // 管家（butler）和专项负责人（lead）只归主节点，别的机器推来不收
      if (it.type === 'topic') {
        const kind: string = str(d.kind);
        if (kind === 'butler' || kind === 'lead') return 0;
        d.node = node;
      } else if (it.type === 'turn' || it.type === 'question') {
        const topicKey: string = str(d.topic_key);
        if (!topicKey) return 0;
        const owned = it.type === 'turn' && topicKey.startsWith('subagent:') && topicKey.length > 9
          ? asRows<{ ok: number }>(await exec.execute(sql`select 1 as ok from topics t
              where coalesce(t.data->>'node', '') = ${node}
                and coalesce(t.data->>'kind', '') not in ('butler', 'lead')
                and jsonb_typeof(t.data->'subagents') = 'array'
                and t.data->'subagents' @> jsonb_build_array(jsonb_build_object('thread_id', ${topicKey.slice(9)}::text))
              limit 1`))[0]
          : asRows<{ ok: number }>(await exec.execute(sql`select 1 as ok from topics
              where key = ${topicKey}
                and coalesce(data->>'node', '') = ${node}
                and coalesce(data->>'kind', '') not in ('butler', 'lead')
              limit 1`))[0];
        if (!owned) return 0;
        d.node = node;
      } else if (it.type === 'settings') {
        if (!NODE_SETTINGS.includes(it.key)) return 0;
      } else return 0;
    } else if (it.type === 'topic' || it.type === 'turn' || it.type === 'question') {
      delete d.node; // 主节点推来的不带机器名；万一带了也去掉，免得被当成别的机器的
    }
    const rev: string = str(it.rev);
    const json: string = JSON.stringify(d);
    switch (it.type) {
      case 'project':
        return this.write(exec, sql`insert into projects(key, title, status, rev, data, updated_at)
          values (${it.key}, ${str(d.title)}, ${str(d.status, '在做')}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
          on conflict (key) do update set title = excluded.title, status = excluded.status,
            rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where projects.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'topic':
        // Covey 数据约定 v12：话题带 last_seq，这个话题 seq 比它大的轮次是推丢了的旧行（在跑时按“轮数 + 1”推的一轮，
        // 回答进来后落在更前的编号上），删掉；不然专项报告把同一个任务的 token 算两遍，还画成在跑
        if (typeof d.last_seq === 'number' && Number.isFinite(d.last_seq) && d.last_seq >= 0) {
          await exec.execute(sql`delete from turns where topic_key = ${it.key} and seq > ${Math.floor(d.last_seq)} and coalesce(data->>'node', '') = ${node}`);
        }
        return this.write(exec, sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
          values (${it.key}, ${str(d.project_key) || null}, ${typeof d.number === 'number' ? d.number : null},
            ${str(d.title)}, ${str(d.state, '空闲')}, ${d.unseen === true}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
          on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
            title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
            data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where coalesce(topics.data->>'node', '') = ${node} and (topics.rev <> excluded.rev or excluded.rev = '')
          returning 1 as n`);
      case 'turn': {
        const body: string = clipBody(str(d.body));
        const rest: string = JSON.stringify({ ...d, body: undefined });
        return this.write(exec, sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
          values (${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${str(d.role, 'agent')},
            ${str(d.status, 'done')}, ${body}, ${rev}, ${rest}::jsonb)
          on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
            role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
            data = excluded.data, _updated_at = now()
          where coalesce(turns.data->>'node', '') = ${node} and (turns.rev <> excluded.rev or excluded.rev = '')
          returning 1 as n`);
      }
      case 'question':
        return this.write(exec, sql`insert into questions(key, topic_key, turn_key, state, rev, data)
          values (${it.key}, ${str(d.topic_key)}, ${str(d.turn_key) || null}, ${str(d.state, 'open')},
            ${rev}, ${json}::jsonb)
          on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
            state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
          where coalesce(questions.data->>'node', '') = ${node} and (questions.rev <> excluded.rev or excluded.rev = '')
          returning 1 as n`);
      case 'settings':
        return this.writeSettings(exec, nodeStateName(it.key, node), rev, d);
      case 'collab':
        // v31：一次协作（docs/web.md 协作与三层记忆）。整条存进 data，读的时候按 shared/collab.ts 的 collabOf 认；
        // 汇总方和状态另存一列，话题页按“汇总方或协助方”找它
        return this.collabWrite(exec, sql`insert into collabs(key, integrator, state, rev, data, updated_at)
          values (${it.key}, ${str(d.integrator)}, ${str(d.state, 'open')}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
          on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
            data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where collabs.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`, inTx);
      case 'login':
        return this.loginDecide(exec, it.key, str(d.decision), inTx);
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

  /** 游标以下有限回查窗口（覆盖双连接并发下低序号晚提交事务，同时避免无限回扫历史未清理行） */
  static readonly INBOX_LOOKBACK_SEQ = 512;
  static readonly INBOX_MAX_EXCLUDE = 64;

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
    while (Date.now() < deadline && !signal?.aborted) {
      const slice: number = Math.min(this.wake ? WAKE_FALLBACK_MS : 400, deadline - Date.now());
      if (slice <= 0) break;
      if (this.wake) {
        // 被叫醒就马上查；没叫醒挂满 WAKE_FALLBACK_MS 才查一次兜底，不再每 400ms 空查
        seenGen = await this.wake.waitForInboxSince(seenGen, slice, signal);
      } else {
        await new Promise((r) => setTimeout(r, slice));
      }
      if (signal?.aborted) break;
      items = await queryOnce();
      if (items.length > 0) break;
    }
    return { items };
  }

  async ack(body: SyncAckRequest, node = ''): Promise<SyncAckResponse> {
    const rows = arr<SyncAckRequest['results'][number]>(body?.results);
    for (const r of rows) {
      if (r?.state !== 'done' && r?.state !== 'failed') {
        throw new BadRequestException('state 只能是 done 或 failed');
      }
    }
    if (!rows.length) return { ok: true, updated: 0 };
    const acked: Array<{ opId: string; state: 'done' | 'failed'; message: string }> = [];
    await this.runTx(async (exec: SqlExecutor) => {
      for (const r of rows) {
        const opId: string = str(r.op_id);
        const msg: string = str(r.message);
        const res = await exec.execute(
          sql`update outbox o set state = ${r.state}, message = ${msg}, acked_at = now(), _updated_at = now()
            where o.op_id = ${opId} and o.state = 'new'
              and coalesce(
                nullif((select t.data->>'node' from topics t where t.key = o.topic_key), ''),
                nullif(o.payload->>'_node', ''),
                ''
              ) = ${node}
            returning 1 as n`,
        );
        if (asRows<{ n: number }>(res).length > 0) {
          acked.push({ opId, state: r.state, message: msg });
        }
      }
    });
    for (const item of acked) {
      this.wake?.notifyAck(item.opId, { state: item.state, message: item.message });
    }
    return { ok: true, updated: acked.length };
  }
}
