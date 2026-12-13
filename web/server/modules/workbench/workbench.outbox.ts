/** 页面的发件箱（POST /api/outbox、GET /api/outbox/:opId）：收下一条操作（形状校验在 workbench.outbox-check.ts）、查它的结果，和最近的发件 */
import { BadRequestException, ConflictException, NotFoundException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import { isOutboxKind, isSyncType, type OutboxRequest, type OutboxResponse, type OutboxStatus, type OutboxView, type SayFile, type SyncRef } from '@shared/api.interface';
import { Batcher, type Executes } from './workbench.guard';
import { checkOutbox, sayFiles } from './workbench.outbox-check';
import { noteOpResultOf } from './workbench.notes';
import { isPluginReadAction, isPluginReadDedupeAction, isSensitivePluginDataExpired, pluginOpResultOf } from './workbench.plugins';
import { artifactFetchResultOf, imAssistResultOf, shareDocResultOf, stepsFetchResultOf, stuckLookResultOf } from './workbench.shapes';
import { arr, asRows, num, obj, safeJson, str } from './workbench.util';
import { wake, waitFor } from './workbench.wake';

/** 挂着等回执时多久查一次库（毫秒） */
export const OUTBOX_STEP_MS = 100;
/** 只读 plugin_op 去重只看最近这么多条发件（seq 主键倒着取一小段），不扫整张表：2 秒内的发件远少于这个数 */
export const PLUGIN_READ_DEDUPE_WINDOW = 512;
/** 发件的 payload 给页面时去掉内部字段 _patched（K5）和 _data（v70 按需步骤回包、v88 产物内容等），只给 GET /api/outbox/:opId 用 */
export const OUT_PAYLOAD = sql.raw(`payload - '_patched' - '_data' - '_node' as payload`);
/**
 * 按需回包的发件（v70 步骤、v71 分享、v80 插件、v82 笔记、v88 产物、v93 聊天区 AI 辅助）：结果放在回执的一次性 data 里，页面按 op_id 取。
 * 它们不进话题的最近发件（不然页面会冒出回执气泡、还挤占那 20 条），已消费的 _data 十分钟后清掉。
 * 话题发件列表、话题轮次接口和清理任务都用这一份；以前各写一份，新加的 artifact_fetch 就漏在了轮次接口里。
 */
export const ON_DEMAND_KINDS = ['steps_fetch', 'share_doc', 'plugin_op', 'note_op', 'artifact_fetch', 'im_assist', 'stuck_look'] as const;
export const ON_DEMAND_KINDS_SQL = sql.raw(`(${ON_DEMAND_KINDS.map((k: string) => `'${k}'`).join(', ')})`);

/** K5：发件 payload 里记的 _patched（{items: [{type, key}], data_rev}）→ OutboxStatus.patched；没有、形状不对是 undefined */
function patchedOf(v: unknown): OutboxStatus['patched'] | undefined {
  const o: Record<string, unknown> = obj(typeof v === 'string' ? safeJson(v) : v);
  const items: SyncRef[] = arr<Record<string, unknown>>(o.items)
    .map((x: Record<string, unknown>) => obj(x))
    .filter((x: Record<string, unknown>) => isSyncType(str(x.type)) && !!str(x.key))
    .map((x: Record<string, unknown>) => ({ type: str(x.type) as SyncRef['type'], key: str(x.key) }));
  if (!items.length) return undefined;
  return { items, ...(typeof o.data_rev === 'string' && o.data_rev ? { data_rev: o.data_rev } : {}) };
}

/** 一个话题或专项最近 n 条发件，新的在前（话题页、专项页、话题轮次的响应都带） */
export async function outboxOf(db: Executes, column: 'topic_key' | 'project_key', key: string, n: number): Promise<OutboxView[]> {
  const res =
    column === 'topic_key'
      ? await db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message,
          _created_at as created_at from outbox where topic_key = ${key} and kind not in ${ON_DEMAND_KINDS_SQL} order by seq desc limit ${n}`)
      : await db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message,
          _created_at as created_at from outbox where project_key = ${key} and kind not in ('plugin_op', 'note_op') order by seq desc limit ${n}`);
  return asRows<OutboxView>(res);
}

/** 发件箱的写和查：门面类（workbench.query.service.ts）转过来 */
export class OutboxStore {
  /** 挂着等回执的请求各自每 100 毫秒查一次：同一时刻的合成一条 `op_id in (...)` */
  private readonly db: Executes;
  private readonly acks: Batcher<string, OutboxStatus>;

  constructor(db: Executes) {
    this.db = db;
    this.acks = new Batcher<string, OutboxStatus>(async (ids: string[]): Promise<Map<string, OutboxStatus>> => {
      const rows = asRows<OutboxStatus & { patched?: unknown; data?: unknown; action?: string | null; acked_at?: unknown }>(await this.db.execute(sql`select op_id, kind, state, coalesce(message, '') as message,
          _created_at as created_at, acked_at, payload->>'action' as action, payload->'_patched' as patched, payload->'_data' as data
        from outbox where op_id in (${sql.join(ids.map((x: string) => sql`${x}`), sql`, `)})`));
      const nowMs: number = Date.now();
      return new Map(rows.map(({ patched, data, action, acked_at, ...r }): [string, OutboxStatus] => {
        const p: OutboxStatus['patched'] | undefined = patchedOf(patched);
        const parsedData = data !== undefined && data !== null ? (typeof data === 'string' ? safeJson(data) : data) : null;
        let d: OutboxStatus['data'] | undefined;
        if (parsedData !== null) {
          if (r.kind === 'share_doc') d = shareDocResultOf(parsedData);
          else if (r.kind === 'artifact_fetch') d = artifactFetchResultOf(parsedData);
          else if (r.kind === 'im_assist') d = imAssistResultOf(parsedData);
          else if (r.kind === 'stuck_look') d = stuckLookResultOf(parsedData);
          else if (r.kind === 'note_op') d = noteOpResultOf(parsedData);
          else if (r.kind === 'plugin_op') {
            d = isSensitivePluginDataExpired(action, acked_at, nowMs) ? undefined : pluginOpResultOf(parsedData);
          } else {
            d = stepsFetchResultOf(parsedData);
          }
        }
        return [r.op_id, { ...r, ...(p ? { patched: p } : {}), ...(d ? { data: d } : {}) }];
      }));
    });
  }

  async addOutbox(req: OutboxRequest, node = ''): Promise<OutboxResponse> {
    const opId: string = str(req?.op_id);
    if (!opId || opId.length > 64) throw new BadRequestException('op_id 不合法');
    if (!isOutboxKind(str(req?.kind))) throw new BadRequestException('kind 不合法');
    const payload: Record<string, unknown> = obj(req.payload);
    const topicKey: string = str(req.topic_key);
    const projectKey: string = str(req.project_key);
    if (topicKey && Buffer.byteLength(topicKey, 'utf8') > 128) throw new BadRequestException('topic_key 太长');
    if (projectKey && Buffer.byteLength(projectKey, 'utf8') > 128) throw new BadRequestException('project_key 太长');
    checkOutbox(req.kind, payload, req);
    // v70：同 (topic_key, job_id) 在途去重与短时缓存复用；已结束轮复用 15 秒，在跑轮缩到 2 秒以尽快拿到最新步骤
    if (req.kind === 'steps_fetch') {
      const jobId: string = str(payload.job_id);
      const runningRow = asRows<{ n: number }>(await this.db.execute(sql`select 1 as n from turns
        where topic_key = ${topicKey} and status = 'running' and role <> 'event'
          and coalesce(data->>'job_id', '') = ${jobId}
        limit 1`))[0];
      const doneCache = runningRow ? sql`interval '2 seconds'` : sql`interval '15 seconds'`;
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where kind = 'steps_fetch' and topic_key = ${topicKey} and payload->>'job_id' = ${jobId}
          and (
            (state = 'new' and _created_at > now() - interval '20 seconds')
            or (state = 'done' and payload->'_data' is not null and acked_at > now() - ${doneCache})
          )
        order by seq desc limit 1`))[0];
      if (reuse) return this.reusedReceipt(reuse);
    }
    // v88：同一轮同一个产物同一种打开方式：在途的 20 秒内、已回执带结果的 15 秒内直接复用，不重复读文件、不重复往网页传
    if (req.kind === 'artifact_fetch') {
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where kind = 'artifact_fetch' and topic_key = ${topicKey} and payload->>'job_id' = ${str(payload.job_id)}
          and (payload - '_patched' - '_data') = ${JSON.stringify(payload)}::jsonb
          and (
            (state = 'new' and _created_at > now() - interval '20 seconds')
            or (state = 'done' and payload->'_data' is not null and acked_at > now() - interval '15 seconds')
          )
        order by seq desc limit 1`))[0];
      if (reuse) return this.reusedReceipt(reuse);
    }
    // v81：工作台与 IM 只读 plugin_op 复用 2 秒内同 (plugin_id, action, params) 的在途或刚完成记录，避免高频并发打爆平台频控。
    // 带 force_refresh 的（页面上点刷新）不复用：用户要的就是这会儿重拉一次
    if (req.kind === 'plugin_op' && isPluginReadDedupeAction(payload.action) && payload.force_refresh !== true) {
      const action: string = str(payload.action);
      const pluginId: string = str(payload.plugin_id);
      // 只看 seq 最大的 PLUGIN_READ_DEDUPE_WINDOW 条：没有命中时（大多数时候）以前要顺序扫完整张发件表（现网 9 千行约 5 ms，随表增长）
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where seq > (select coalesce(max(seq), 0) from outbox) - ${PLUGIN_READ_DEDUPE_WINDOW}
          and kind = 'plugin_op'
          and payload->>'action' = ${action}
          and payload->>'plugin_id' = ${pluginId}
          and (payload - '_patched' - '_data') = ${JSON.stringify(payload)}::jsonb
          and (
            (state = 'new' and _created_at > now() - interval '2 seconds')
            or (state = 'done' and payload->'_data' is not null and acked_at > now() - interval '2 seconds')
          )
        order by seq desc limit 1`))[0];
      if (reuse) return reuse;
    }
    // 敏感词脱敏已下线：旧页面还带着的 redaction 直接丢掉，不报错也不往下传
    if (req.kind === 'launch' || req.kind === 'switch') delete payload.redaction;
    // v25/v87/v100：say、launch、回答问题卡（answer）以及聊天插件发信（im_send / im_reply）共用 /api/uploads 校验与绑定
    const isImMediaWrite: boolean =
      req.kind === 'plugin_op' && (payload.action === 'im_send' || payload.action === 'im_reply');
    // 不处理、撤销和暂停自动推进的 answer 不带附件（Covey 也不看），不为它们查 uploads
    const answersWithFiles: boolean = req.kind === 'answer'
      && payload.aside !== true && payload.restore !== true && payload.hold_auto !== true;
    const takesFiles: boolean = req.kind === 'say' || req.kind === 'launch' || answersWithFiles || isImMediaWrite;
    if (takesFiles && payload.files !== undefined) {
      const files: SayFile[] = sayFiles(payload.files);
      payload.files = files;
      if (files.length) {
        const ids: string[] = files.map((f: SayFile) => f.id);
        const ok = asRows<{ n: number }>(await this.db.execute(sql`select count(*)::int as n from uploads
          where id in (${sql.join(ids.map((x: string) => sql`${x}`), sql`, `)}) and done and expires_at > now()`))[0];
        if (num(ok?.n) !== new Set(ids).size) throw new BadRequestException('有附件没传完或已过期，删掉重传');
      }
    }
    const storedPayload: Record<string, unknown> = node ? { ...payload, _node: node } : payload;
    const res = await this.db.execute(
      sql`insert into outbox(op_id, kind, topic_key, project_key, payload)
        values (${opId}, ${req.kind}, ${str(req.topic_key) || null}, ${str(req.project_key) || null},
          ${JSON.stringify(storedPayload)}::jsonb)
        on conflict (op_id) do nothing returning seq::int as seq, op_id, state`,
    );
    const row = asRows<OutboxResponse>(res)[0];
    if (!row) throw new ConflictException('这个操作已经发过了');
    // 同进程里挂着等取件的 Covey 请求（/sync/inbox?wait=）马上取走，不用等下一次查库
    wake('inbox');
    return row;
  }

  /**
   * 按需拉取（steps_fetch、artifact_fetch）复用到已回执的旧单时，把旧单的回执和结果数据一起带回去。
   * 只回 seq、op_id、state 的话，页面看到 done 就收工，手里没有正文（产物 15 秒内再开一次报「回执缺少产物内容」）。
   * 还在途（new）的旧单照旧只回这三项，页面接着按旧 op_id 等回执。
   */
  private async reusedReceipt(row: OutboxResponse): Promise<OutboxResponse> {
    if (row.state !== 'done') return row;
    const status: OutboxStatus = await this.outboxStatus(row.op_id);
    return {
      seq: row.seq,
      op_id: row.op_id,
      state: status.state,
      message: status.message,
      ...(status.patched ? { patched: status.patched } : {}),
      ...(status.data ? { data: status.data } : {}),
    };
  }

  /**
   * 建单并在只读 plugin_op 带 waitMs > 0 时原地等回执一跳直返，省去前端二次 GET /api/outbox/:opId 往返。
   * 写操作或非 plugin_op 忽略 waitMs 立即返回建单结果；等满超时仍未 ack 时返回 state='new' 由前端无缝续轮询。
   */
  async addOutboxAndWait(
    req: OutboxRequest,
    waitMs = 0,
    aborted: () => boolean = () => false,
    node = '',
  ): Promise<OutboxResponse> {
    const created: OutboxResponse = await this.addOutbox(req, node);
    const action: unknown = (req?.payload as Record<string, unknown> | undefined)?.action;
    if (waitMs <= 0 || req?.kind !== 'plugin_op' || !isPluginReadAction(action)) {
      return created;
    }
    // 刚建（或复用到还在途）的单是 new：第一次查库一定还是 new，直接挂着等 Covey 的回执叫醒，省一次查库和攒批的 15 毫秒
    const status: OutboxStatus = await this.outboxStatus(
      created.op_id,
      created.state === 'new' ? waitMs : 0,
      aborted,
      created.state === 'new' ? { op_id: created.op_id, state: 'new', message: '' } as OutboxStatus : null,
    );
    return {
      seq: created.seq,
      op_id: created.op_id,
      state: status.state,
      message: status.message,
      ...(status.patched ? { patched: status.patched } : {}),
      ...(status.data ? { data: status.data } : {}),
      waited: true,
    };
  }

  /**
   * 一条发件的结果（页面按 op_id 问）。waitMs > 0（?wait=<秒>）：它还是 new 就挂着，每 100 毫秒查一次库
   * （同进程里 Covey 回执会提前叫醒），最多等 waitMs 毫秒，不是 new 了马上返回；没有这条发件仍是 404。不带 wait 和以前一样。
   */
  async outboxStatus(
    opId: string,
    waitMs = 0,
    aborted: () => boolean = () => false,
    pending: OutboxStatus | null = null,
  ): Promise<OutboxStatus> {
    let last: OutboxStatus | null = pending;
    // pending：调用方刚知道它还是 new（建单时），第一次不查库，直接挂着等
    let skip: boolean = pending !== null && waitMs > 0;
    const read = async (): Promise<OutboxStatus> => {
      const row: OutboxStatus | undefined = await this.acks.get(opId);
      if (!row) throw new NotFoundException('没有这条发件');
      last = row;
      return row;
    };
    return waitFor<OutboxStatus>(
      'ack',
      waitMs,
      OUTBOX_STEP_MS,
      async () => {
        if (skip) {
          skip = false;
          return null;
        }
        const row: OutboxStatus = await read();
        return row.state === 'new' ? null : row;
      },
      () => last as unknown as OutboxStatus,
      aborted,
    );
  }
}
