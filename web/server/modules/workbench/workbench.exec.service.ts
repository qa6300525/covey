import { BadRequestException, Inject, Injectable, OnModuleDestroy, OnModuleInit, Optional } from '@nestjs/common';
import { DRIZZLE_DATABASE, type PostgresJsDatabase } from '@lark-apaas/fullstack-nestjs-core';
import { randomBytes } from 'crypto';
import { sql } from 'drizzle-orm';
import { asRows, nodeName, num, obj, str } from './workbench.util';
import { WorkbenchWakeService } from './workbench.wake.service';

/**
 * 远端执行中转（阶段一解耦：大脑在 Mac / 执行环境在 win-pc 等节点）。
 *
 * 复用现有 `sync_state` 表（无需 DDL 建表迁移，零侵入现有 Covey 同步与看板）：
 *   - `exec_hb:<node>`：节点心跳与能力快照
 *   - `exec:<call_id>`：单次工具调用的排队与结果（10 分钟后自动清理）
 * 单实例下通过内存 waiters 毫秒级唤醒，多实例下在长轮询窗口内每 400ms 回查数据库兜底。
 */

const CALL_ID_RE = /^[0-9a-f]{16,40}$/u;
const HB_PREFIX = 'exec_hb:';
const CALL_PREFIX = 'exec:';
const CALL_TTL_MS = 10 * 60 * 1000;
const ONLINE_WINDOW_MS = 60 * 1000;
const SWEEP_INTERVAL_MS = 5 * 60 * 1000;
const MULTI_POD_POLL_MS = 400;
const PG_NOTIFY_POLL_MS = 2500;
const MAX_WAIT_MS = 30_000;
const MAX_PAYLOAD_BYTES = 700 * 1024;

export interface ExecCallRecord {
  call_id: string;
  node: string;
  tool: string;
  args: Record<string, unknown>;
  timeout_sec: number;
  status: 'pending' | 'running' | 'done' | 'error' | 'cancelled';
  ok: boolean | null;
  result: unknown;
  error: string;
  created_at: number;
  updated_at: number;
}

export interface ExecNodeSummary {
  node: string;
  online: boolean;
  age_sec: number;
  last_seen: string;
  info: Record<string, unknown>;
}

interface SyncStateRow {
  name: string;
  value: unknown;
}

function parseJsonValue(v: unknown): Record<string, unknown> {
  if (typeof v === 'string') {
    try {
      return obj(JSON.parse(v));
    } catch {
      return {};
    }
  }
  return obj(v);
}

function assertNode(raw: unknown): string {
  const n: string | null = nodeName(raw);
  if (!n) throw new BadRequestException('node 必须是合法机器名（小写字母、数字、- 和 _，不超过 32 字）');
  return n;
}

function assertCallId(raw: unknown): string {
  const id: string = str(raw).trim().toLowerCase();
  if (!CALL_ID_RE.test(id)) throw new BadRequestException('call_id 不合法');
  return id;
}

function assertPayloadSize(payload: unknown): string {
  const text: string = JSON.stringify(payload);
  if (Buffer.byteLength(text, 'utf8') > MAX_PAYLOAD_BYTES) {
    throw new BadRequestException(`单次中转负载超过上限（${MAX_PAYLOAD_BYTES} 字节）`);
  }
  return text;
}

@Injectable()
export class WorkbenchExecService implements OnModuleInit, OnModuleDestroy {
  private lastSweep = 0;
  private readonly nodeWaiters = new Map<string, Set<() => void>>();
  private readonly callWaiters = new Map<string, Set<() => void>>();
  private offWake: (() => void) | null = null;

  constructor(
    @Inject(DRIZZLE_DATABASE) private readonly db: PostgresJsDatabase,
    @Optional() private readonly wake?: WorkbenchWakeService,
  ) {}

  onModuleInit(): void {
    if (!this.wake) return;
    this.offWake = this.wake.onExecWake((ev) => {
      if (ev.kind === 'node') this.notify(this.nodeWaiters, ev.key);
      else this.notify(this.callWaiters, ev.key);
    });
  }

  onModuleDestroy(): void {
    this.offWake?.();
    this.offWake = null;
  }

  private pollSliceMs(): number {
    return this.wake?.isCrossPodActive() ? PG_NOTIFY_POLL_MS : MULTI_POD_POLL_MS;
  }

  private notify(map: Map<string, Set<() => void>>, key: string): void {
    const set = map.get(key);
    if (!set) return;
    map.delete(key);
    for (const fn of Array.from(set)) fn();
  }

  private waitOnce(map: Map<string, Set<() => void>>, key: string, ms: number, signal?: AbortSignal): Promise<void> {
    if (ms <= 0 || signal?.aborted) return Promise.resolve();
    return new Promise<void>((resolve) => {
      let done = false;
      const finish = (): void => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        signal?.removeEventListener('abort', finish);
        const set = map.get(key);
        if (set) {
          set.delete(finish);
          if (!set.size) map.delete(key);
        }
        resolve();
      };
      let set = map.get(key);
      if (!set) {
        set = new Set();
        map.set(key, set);
      }
      set.add(finish);
      const timer = setTimeout(finish, ms);
      signal?.addEventListener('abort', finish, { once: true });
    });
  }

  private async maybeSweep(now: number): Promise<void> {
    if (now - this.lastSweep < SWEEP_INTERVAL_MS) return;
    this.lastSweep = now;
    const cutoff: string = new Date(now - CALL_TTL_MS).toISOString();
    try {
      await this.db.execute(sql`delete from sync_state where name like 'exec:%' and _updated_at < ${cutoff}`);
    } catch {
      // Best-effort cleanup; never fail foreground calls.
    }
  }

  async heartbeat(rawNode: string, body: Record<string, unknown>): Promise<{ ok: true; node: string }> {
    const node: string = assertNode(rawNode);
    const now: number = Date.now();
    const record = {
      node,
      last_seen: now,
      last_seen_iso: new Date(now).toISOString(),
      info: obj(body),
    };
    const text: string = assertPayloadSize(record);
    const key = `${HB_PREFIX}${node}`;
    await this.db.execute(
      sql`insert into sync_state(name, value) values (${key}, ${text}::jsonb)
          on conflict (name) do update set value = excluded.value, _updated_at = now()`,
    );
    await this.maybeSweep(now);
    return { ok: true, node };
  }

  async listNodes(): Promise<{ ok: true; nodes: ExecNodeSummary[] }> {
    const now: number = Date.now();
    const res = await this.db.execute(sql`select name, value from sync_state where name like 'exec_hb:%'`);
    const rows = asRows<SyncStateRow>(res);
    const nodes: ExecNodeSummary[] = [];
    for (const row of rows) {
      const val = parseJsonValue(row.value);
      const node: string = str(val.node) || row.name.slice(HB_PREFIX.length);
      const lastSeen: number = num(val.last_seen, 0);
      const ageMs: number = Math.max(0, now - lastSeen);
      nodes.push({
        node,
        online: lastSeen > 0 && ageMs <= ONLINE_WINDOW_MS,
        age_sec: Math.round(ageMs / 100) / 10,
        last_seen: str(val.last_seen_iso),
        info: obj(val.info),
      });
    }
    nodes.sort((a, b) => a.age_sec - b.age_sec);
    return { ok: true, nodes };
  }

  async enqueueCall(body: Record<string, unknown>): Promise<{ ok: true; call_id: string }> {
    const node: string = assertNode(body?.node);
    const tool: string = str(body?.tool).trim();
    if (!tool || tool.length > 64) throw new BadRequestException('tool 必填且不超过 64 字符');
    const timeoutSec: number = Math.max(5, Math.min(Math.floor(num(body?.timeout_sec, 120)), 660));
    const now: number = Date.now();
    const callId: string = randomBytes(12).toString('hex');
    const record: ExecCallRecord = {
      call_id: callId,
      node,
      tool,
      args: obj(body?.args),
      timeout_sec: timeoutSec,
      status: 'pending',
      ok: null,
      result: null,
      error: '',
      created_at: now,
      updated_at: now,
    };
    const text: string = assertPayloadSize(record);
    const key = `${CALL_PREFIX}${callId}`;
    await this.db.execute(sql`insert into sync_state(name, value) values (${key}, ${text}::jsonb)`);
    this.notify(this.nodeWaiters, node);
    this.wake?.notifyExec('node', node);
    await this.maybeSweep(now);
    return { ok: true, call_id: callId };
  }

  private async tryClaimNext(node: string): Promise<ExecCallRecord | null> {
    const res = await this.db.execute(
      sql`select name, value from sync_state
          where name like 'exec:%'
            and value->>'node' = ${node}
            and value->>'status' = 'pending'
          order by _created_at asc
          limit 5`,
    );
    const rows = asRows<SyncStateRow>(res);
    const now: number = Date.now();
    for (const row of rows) {
      const rec = parseJsonValue(row.value) as unknown as ExecCallRecord;
      if (!rec.call_id) continue;
      const updated: ExecCallRecord = { ...rec, status: 'running', updated_at: now };
      const text: string = JSON.stringify(updated);
      const claimRes = await this.db.execute(
        sql`update sync_state
            set value = ${text}::jsonb, _updated_at = now()
            where name = ${row.name} and value->>'status' = 'pending'
            returning name`,
      );
      if (asRows(claimRes).length > 0) {
        return updated;
      }
    }
    return null;
  }

  async pollNode(
    rawNode: string,
    waitMsRaw: number,
    signal?: AbortSignal,
  ): Promise<{ ok: true; call: { call_id: string; tool: string; args: Record<string, unknown>; timeout_sec: number } | null }> {
    const node: string = assertNode(rawNode);
    const waitMs: number = Math.max(0, Math.min(Math.floor(waitMsRaw || 0), MAX_WAIT_MS));
    const deadline: number = Date.now() + waitMs;

    while (true) {
      const claimed = await this.tryClaimNext(node);
      if (claimed) {
        return {
          ok: true,
          call: {
            call_id: claimed.call_id,
            tool: claimed.tool,
            args: obj(claimed.args),
            timeout_sec: num(claimed.timeout_sec, 120),
          },
        };
      }
      const rem: number = deadline - Date.now();
      if (rem <= 0 || signal?.aborted) {
        return { ok: true, call: null };
      }
      await this.waitOnce(this.nodeWaiters, node, Math.min(rem, this.pollSliceMs()), signal);
    }
  }

  async submitResult(
    rawNode: string,
    body: Record<string, unknown>,
  ): Promise<{ ok: boolean; error?: string; already_final?: boolean }> {
    const node: string = assertNode(rawNode);
    const callId: string = assertCallId(body?.call_id);
    const key = `${CALL_PREFIX}${callId}`;
    const res = await this.db.execute(sql`select name, value from sync_state where name = ${key}`);
    const rows = asRows<SyncStateRow>(res);
    if (!rows.length) {
      return { ok: false, error: 'call_id 不存在或已过期' };
    }
    const rec = parseJsonValue(rows[0].value) as unknown as ExecCallRecord;
    if (rec.node !== node) {
      return { ok: false, error: 'call_id 不属于该节点' };
    }
    if (rec.status === 'done' || rec.status === 'error' || rec.status === 'cancelled') {
      return { ok: true, already_final: true };
    }
    const okFlag: boolean = Boolean(body?.ok);
    const updated: ExecCallRecord = {
      ...rec,
      status: okFlag ? 'done' : 'error',
      ok: okFlag,
      result: body?.result ?? null,
      error: str(body?.error),
      updated_at: Date.now(),
    };
    const text: string = assertPayloadSize(updated);
    await this.db.execute(sql`update sync_state set value = ${text}::jsonb, _updated_at = now() where name = ${key}`);
    this.notify(this.callWaiters, callId);
    this.wake?.notifyExec('call', callId);
    return { ok: true };
  }

  async getResult(
    rawCallId: string,
    waitMsRaw: number,
    signal?: AbortSignal,
  ): Promise<Record<string, unknown>> {
    const callId: string = assertCallId(rawCallId);
    const waitMs: number = Math.max(0, Math.min(Math.floor(waitMsRaw || 0), MAX_WAIT_MS));
    const deadline: number = Date.now() + waitMs;
    const key = `${CALL_PREFIX}${callId}`;

    while (true) {
      const res = await this.db.execute(sql`select name, value from sync_state where name = ${key}`);
      const rows = asRows<SyncStateRow>(res);
      if (!rows.length) {
        return { ok: false, call_id: callId, status: 'expired', error: 'call_id 不存在或已过期' };
      }
      const rec = parseJsonValue(rows[0].value) as unknown as ExecCallRecord;
      if (rec.status === 'done' || rec.status === 'error' || rec.status === 'cancelled') {
        return {
          ok: true,
          call_id: callId,
          status: rec.status,
          call_ok: rec.ok,
          result: rec.result,
          error: rec.error,
        };
      }
      const rem: number = deadline - Date.now();
      if (rem <= 0 || signal?.aborted) {
        return { ok: true, call_id: callId, status: rec.status };
      }
      await this.waitOnce(this.callWaiters, callId, Math.min(rem, this.pollSliceMs()), signal);
    }
  }

  async cancelCall(body: Record<string, unknown>): Promise<{ ok: boolean; error?: string }> {
    const callId: string = assertCallId(body?.call_id);
    const key = `${CALL_PREFIX}${callId}`;
    const res = await this.db.execute(sql`select name, value from sync_state where name = ${key}`);
    const rows = asRows<SyncStateRow>(res);
    if (!rows.length) return { ok: false, error: 'call_id 不存在' };
    const rec = parseJsonValue(rows[0].value) as unknown as ExecCallRecord;
    if (rec.status === 'pending' || rec.status === 'running') {
      const updated: ExecCallRecord = {
        ...rec,
        status: 'cancelled',
        ok: false,
        error: '已取消',
        updated_at: Date.now(),
      };
      const text: string = JSON.stringify(updated);
      await this.db.execute(sql`update sync_state set value = ${text}::jsonb, _updated_at = now() where name = ${key}`);
      this.notify(this.callWaiters, callId);
      this.wake?.notifyExec('call', callId);
    }
    return { ok: true };
  }
}
