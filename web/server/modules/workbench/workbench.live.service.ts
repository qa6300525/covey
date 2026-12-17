import { Inject, Injectable, Logger, OnModuleDestroy, OnModuleInit, Optional } from '@nestjs/common';
import type { Response } from 'express';
import { DRIZZLE_DATABASE, type PostgresJsDatabase } from '@lark-apaas/fullstack-nestjs-core';
import { sql } from 'drizzle-orm';
import type {
  TurnLiveRequest,
  TurnLiveResponse,
  TurnLiveSseEvent,
  TurnView,
} from '@shared/api.interface';
import {
  formatSseFrame,
  formatSsePing,
  LIVE_CAPABILITIES,
  LIVE_PERSIST_INTERVAL_MS,
  mergeLiveIntoTurn,
  SSE_DEFAULT_MAX_AGE_MS,
  SSE_HEARTBEAT_MS,
  SSE_RECONNECT_MAX_MS,
  SSE_RECONNECT_MIN_MS,
  TurnLiveStore,
  type LiveTurnRecord,
} from './workbench.live.logic';
import { WorkbenchWakeService, type LiveWakeSignal } from './workbench.wake.service';
import { asRows, obj } from './workbench.util';

interface SseClient {
  topicKey: string;
  res: Response;
  heartbeatTimer: ReturnType<typeof setInterval>;
  reconnectTimer: ReturnType<typeof setTimeout>;
  closed: boolean;
}

function configuredSseMaxAgeMs(): number {
  const raw = Number(process.env.COVEY_SSE_MAX_AGE_MS ?? SSE_DEFAULT_MAX_AGE_MS);
  if (!Number.isFinite(raw) || raw <= 0) return SSE_DEFAULT_MAX_AGE_MS;
  return Math.min(SSE_RECONNECT_MAX_MS, Math.max(SSE_RECONNECT_MIN_MS, Math.floor(raw)));
}

/**
 * v63 Wave 3 实时流式服务（TurnLiveService + SseHub）：
 * - 接收 Bridge `POST /openapi/sync/turn-live` 增量帧，写入进程内热缓存并 1.5s 节流落 PG；
 * - 经 PG `NOTIFY covey_live`（<160B 轻量信号）实现妙搭多副本扇出；
 * - 维护 `GET /api/topics/:key/stream` SSE 订阅池（15s `: ping` 心跳、55-120s 平滑 `event: reconnect`）。
 */
@Injectable()
export class WorkbenchLiveService implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(WorkbenchLiveService.name);
  private readonly store = new TurnLiveStore();
  private readonly subscribers = new Map<string, Set<SseClient>>();
  private readonly persistTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private unsubWake: (() => void) | null = null;
  private destroyed = false;

  constructor(
    @Inject(DRIZZLE_DATABASE) private readonly db: PostgresJsDatabase,
    @Optional() private readonly wake?: WorkbenchWakeService,
  ) {}

  onModuleInit(): void {
    if (this.wake) {
      this.unsubWake = this.wake.onLiveWake((sig: LiveWakeSignal) => {
        void this.handleCrossPodSignal(sig);
      });
    }
  }

  onModuleDestroy(): void {
    this.destroyed = true;
    this.unsubWake?.();
    this.unsubWake = null;
    for (const timer of this.persistTimers.values()) clearTimeout(timer);
    this.persistTimers.clear();
    for (const set of this.subscribers.values()) {
      for (const client of Array.from(set)) this.closeClient(client);
    }
    this.subscribers.clear();
  }

  getOverlay(topicKey: string): LiveTurnRecord | null {
    return this.store.get(topicKey);
  }

  applyOverlayToTurn(topicKey: string, turn: TurnView): TurnView {
    const rec = this.store.get(topicKey);
    return rec ? mergeLiveIntoTurn(turn, rec) : turn;
  }

  async ingest(req: TurnLiveRequest, node = ''): Promise<TurnLiveResponse> {
    const items = Array.isArray(req?.items) ? req.items.slice(0, 100) : [];
    const syncSeq = typeof req?.sync_seq === 'number' && Number.isFinite(req.sync_seq) ? Math.floor(req.sync_seq) : 0;
    const effectiveNode = node || (typeof req?.node === 'string' && req.node !== 'main' && req.node !== 'rubrics' ? '' : '');
    let accepted = 0;

    for (const item of items) {
      const result = this.store.ingest(item, effectiveNode, syncSeq);
      if (!result.accepted || !result.record || !result.sseEvent) continue;
      accepted += 1;

      const rec = result.record;
      const ev = result.sseEvent;
      if (result.terminal) {
        await this.persistNow(rec.topic_key);
        this.broadcast(rec.topic_key, 'done', { turn_seq: rec.turn_seq, status: rec.status }, `${rec.turn_seq}:${rec.live_seq}`);
        this.wake?.notifyLive({ t: rec.topic_key, seq: rec.turn_seq, lseq: rec.live_seq, st: 'done' });
        this.store.markDone(rec.topic_key, rec.turn_seq, rec.status);
      } else {
        this.broadcast(rec.topic_key, 'live', ev, `${rec.turn_seq}:${rec.live_seq}`);
        // 阶段切换立即落盘再发跨 Pod 信号；普通增量在 1.5s 节流落盘完成后再发跨 Pod 信号，避免对端读到落盘前旧行
        if (result.stageChanged) {
          void this.persistNow(rec.topic_key).finally(() => {
            this.wake?.notifyLive({ t: rec.topic_key, seq: rec.turn_seq, lseq: rec.live_seq, st: rec.live_stage?.code ?? 'running' });
          });
        } else {
          this.schedulePersist(rec.topic_key);
        }
      }
    }

    return { ok: true, accepted, capabilities: [...LIVE_CAPABILITIES] };
  }

  markDone(topicKey: string, turnSeq: number, status = 'done'): void {
    const rec = this.store.get(topicKey);
    if (rec && turnSeq >= rec.turn_seq) {
      this.broadcast(topicKey, 'done', { turn_seq: turnSeq, status }, `${turnSeq}:${rec.live_seq + 1}`);
      this.wake?.notifyLive({ t: topicKey, seq: turnSeq, lseq: rec.live_seq + 1, st: 'done' });
    }
    const timer = this.persistTimers.get(topicKey);
    if (timer) {
      clearTimeout(timer);
      this.persistTimers.delete(topicKey);
    }
    this.store.markDone(topicKey, turnSeq, status);
  }

  subscribe(
    topicKey: string,
    res: Response,
    opts?: { turnSeq?: number | null; lastLiveSeq?: number | null; maxAgeMs?: number; heartbeatMs?: number },
  ): void {
    const heartbeatMs = opts?.heartbeatMs ?? SSE_HEARTBEAT_MS;
    const maxAgeMs = opts?.maxAgeMs ?? configuredSseMaxAgeMs();

    res.status(200);
    res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache, no-transform');
    res.setHeader('Connection', 'keep-alive');
    res.setHeader('X-Accel-Buffering', 'no');
    res.flushHeaders?.();

    const writeSafe = (chunk: string): boolean => {
      if (res.writableEnded || res.destroyed) return false;
      try {
        res.write(chunk);
        return true;
      } catch {
        return false;
      }
    };

    writeSafe(
      formatSseFrame('connected', {
        mode: 'sse',
        topic_key: topicKey,
        heartbeat_ms: heartbeatMs,
        max_age_ms: maxAgeMs,
        server_ts: Date.now(),
      }),
    );

    const snap = this.store.snapshotEvent(topicKey);
    if (snap && (opts?.lastLiveSeq == null || snap.live_seq > opts.lastLiveSeq || (opts.turnSeq != null && snap.turn_seq > opts.turnSeq))) {
      writeSafe(formatSseFrame('live', snap, `${snap.turn_seq}:${snap.live_seq}`));
    }

    const client: SseClient = {
      topicKey,
      res,
      closed: false,
      heartbeatTimer: setInterval(() => {
        if (!writeSafe(formatSsePing())) this.closeClient(client);
      }, heartbeatMs),
      reconnectTimer: setTimeout(() => {
        writeSafe(formatSseFrame('reconnect', { reason: 'max_age', server_ts: Date.now() }));
        this.closeClient(client);
      }, maxAgeMs),
    };
    client.heartbeatTimer.unref?.();
    client.reconnectTimer.unref?.();

    let set = this.subscribers.get(topicKey);
    if (!set) {
      set = new Set<SseClient>();
      this.subscribers.set(topicKey, set);
    }
    set.add(client);

    res.once('close', () => this.closeClient(client));
    res.once('error', () => this.closeClient(client));
  }

  private closeClient(client: SseClient): void {
    if (client.closed) return;
    client.closed = true;
    clearInterval(client.heartbeatTimer);
    clearTimeout(client.reconnectTimer);
    const set = this.subscribers.get(client.topicKey);
    if (set) {
      set.delete(client);
      if (set.size === 0) this.subscribers.delete(client.topicKey);
    }
    if (!client.res.writableEnded && !client.res.destroyed) {
      try {
        client.res.end();
      } catch {
        // ignore
      }
    }
  }

  private broadcast(topicKey: string, event: string, data: unknown, id?: string): void {
    const set = this.subscribers.get(topicKey);
    if (!set || set.size === 0) return;
    const frame = formatSseFrame(event, data, id);
    for (const client of Array.from(set)) {
      if (client.closed || client.res.writableEnded || client.res.destroyed) {
        this.closeClient(client);
        continue;
      }
      try {
        client.res.write(frame);
      } catch {
        this.closeClient(client);
      }
    }
  }

  private schedulePersist(topicKey: string): void {
    if (this.destroyed || this.persistTimers.has(topicKey)) return;
    const timer = setTimeout(() => {
      this.persistTimers.delete(topicKey);
      void this.persistNow(topicKey).then((persisted) => {
        if (!persisted) return;
        this.wake?.notifyLive({
          t: persisted.topic_key,
          seq: persisted.turn_seq,
          lseq: persisted.live_seq,
          st: persisted.live_stage?.code ?? 'running',
        });
      });
    }, LIVE_PERSIST_INTERVAL_MS);
    timer.unref?.();
    this.persistTimers.set(topicKey, timer);
  }

  private async persistNow(topicKey: string): Promise<LiveTurnRecord | null> {
    if (this.destroyed) return null;
    const timer = this.persistTimers.get(topicKey);
    if (timer) {
      clearTimeout(timer);
      this.persistTimers.delete(topicKey);
    }
    const rec = this.store.get(topicKey);
    if (!rec || !rec.dirty) return null;
    const liveSeq = rec.live_seq;
    // 严格隔离 _live_seq 与 web-push 的 _sync_seq：快通道落盘绝不覆写 turns._sync_seq，避免 PG 拒收慢到达的完整步骤与终态 done
    const patch: Record<string, unknown> = {
      live_seq: rec.live_seq,
      _live_seq: rec.live_seq,
      heartbeat_at: rec.heartbeat_at,
      process_alive: rec.process_alive,
      ...(rec.live_stage ? { live_stage: rec.live_stage } : {}),
      ...(rec.ttft_ms !== null ? { ttft_ms: rec.ttft_ms } : {}),
      ...(rec.retry ? { retry: rec.retry } : {}),
      ...(rec.failover ? { failover: rec.failover } : {}),
      ...(rec.reasoning_preview ? { reasoning_preview: rec.reasoning_preview } : {}),
      ...(rec.reasoning_chars > 0 ? { reasoning_chars: rec.reasoning_chars } : {}),
    };
    const m = rec.metrics;
    if (typeof m.elapsed_s === 'number') patch.seconds = m.elapsed_s;
    if (typeof m.tps === 'number') patch.speed = m.tps;
    else if (typeof m.speed === 'number') patch.speed = m.speed;
    // JSONB || replaces nested objects. Only full sync persists usage; live metrics may contain output alone.
    if (typeof m.context_used === 'number' && typeof m.context_limit === 'number') {
      patch.context = { used: m.context_used, limit: m.context_limit };
    }
    try {
      await this.db.execute(sql`update turns
        set body = case when length(${rec.body}) >= length(body) and length(${rec.body}) > 0 then ${rec.body} else body end,
            data = data || ${JSON.stringify(patch)}::jsonb,
            _updated_at = now()
        where topic_key = ${rec.topic_key}
          and seq = ${rec.turn_seq}
          and status = 'running'
          and coalesce((data->>'_live_seq')::integer, coalesce((data->>'live_seq')::integer, -1)) <= ${liveSeq}`);
      this.store.markPersisted(topicKey, liveSeq);
      return rec;
    } catch (e) {
      this.logger.warn(`turn-live 节流落盘失败（不阻塞直推）：${e instanceof Error ? e.message : String(e)}`);
      return null;
    }
  }

  /** 多副本收到 PG NOTIFY covey_live：仅当本 Pod 有活跃订阅且本地热缓存落后时回查一次热行补推 */
  private async handleCrossPodSignal(sig: LiveWakeSignal): Promise<void> {
    if (this.destroyed) return;
    const set = this.subscribers.get(sig.t);
    if (!set || set.size === 0) return;
    const local = this.store.get(sig.t);
    if (sig.st === 'done') {
      if (!local || sig.seq >= local.turn_seq) {
        this.broadcast(sig.t, 'done', { turn_seq: sig.seq, status: 'done' }, `${sig.seq}:${sig.lseq}`);
        this.store.markDone(sig.t, sig.seq, 'done');
      }
      return;
    }
    if (local && local.turn_seq === sig.seq && local.live_seq >= sig.lseq) return;
    try {
      const res = await this.db.execute(sql`select key, seq, status, body, data from turns
        where topic_key = ${sig.t} and seq = ${sig.seq} limit 1`);
      const row = asRows<{ key: string; seq: number; status: string; body: string; data: unknown }>(res)[0];
      if (!row) return;
      const d = obj(row.data);
      const ev: TurnLiveSseEvent = {
        topic_key: sig.t,
        turn_key: row.key,
        turn_seq: row.seq,
        job_id: typeof d.job_id === 'string' ? d.job_id : null,
        live_seq: typeof d._live_seq === 'number' ? d._live_seq : (typeof d.live_seq === 'number' ? d.live_seq : sig.lseq),
        ...(d.live_stage && typeof d.live_stage === 'object' ? { live_stage: d.live_stage as TurnLiveSseEvent['live_stage'] } : {}),
        heartbeat_at: typeof d.heartbeat_at === 'number' ? d.heartbeat_at : null,
        process_alive: d.process_alive !== false,
        ...(typeof d.ttft_ms === 'number' ? { ttft_ms: d.ttft_ms } : {}),
        ...(d.retry && typeof d.retry === 'object' ? { retry: d.retry as TurnLiveSseEvent['retry'] } : {}),
        ...(d.failover && typeof d.failover === 'object' ? { failover: d.failover as TurnLiveSseEvent['failover'] } : {}),
        ...(typeof d.reasoning_preview === 'string' && d.reasoning_preview ? { reasoning_preview: d.reasoning_preview } : {}),
        ...(typeof d.reasoning_chars === 'number' && d.reasoning_chars > 0 ? { reasoning_chars: d.reasoning_chars } : {}),
        ...(row.body ? { full_text: row.body } : {}),
        ...(Array.isArray(d.live_events) ? { delta_events: d.live_events as TurnLiveSseEvent['delta_events'] } : {}),
        ...(Array.isArray(d.steps) ? { delta_steps: d.steps as TurnLiveSseEvent['delta_steps'] } : {}),
        status: row.status,
      };
      this.broadcast(sig.t, row.status === 'running' ? 'live' : 'done', ev, `${row.seq}:${ev.live_seq}`);
    } catch {
      // 跨 Pod 补查偶发失败时由下次信号或降级轮询收敛
    }
  }
}
