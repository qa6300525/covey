import { Inject, Injectable, Logger, OnModuleDestroy, OnModuleInit, Optional } from '@nestjs/common';
import { DRIZZLE_DATABASE, type PostgresJsDatabase } from '@lark-apaas/fullstack-nestjs-core';
import { sql } from 'drizzle-orm';
import { PG_CHANNEL_ACK, PG_CHANNEL_EXEC, PG_CHANNEL_INBOX, PG_CHANNEL_LIVE, WakeHub } from './workbench.wake.logic';

export type { AckSnapshot, ExecWakeEvent, LiveWakeSignal } from './workbench.wake.logic';

interface PostgresListenHandle {
  unlisten(): Promise<void>;
}

interface PostgresLikeClient {
  listen?: (
    channel: string,
    onNotify: (payload: string) => void,
    onListen?: () => void,
  ) => Promise<PostgresListenHandle>;
  end?: () => Promise<void>;
}

/**
 * 跨 Pod 唤醒服务（T379）：
 * - Postgres 环境（妙搭多副本 / 外部 PG）：订阅 PG 原生 LISTEN/NOTIFY（covey_inbox / covey_ack / covey_exec），
 *   把写操作与回执秒级广播到全部副本；连接断开自动退回本地兜底轮询，后台指数退避重连。
 * - PGlite 单进程自托管：零额外连接，保持纯内存唤醒行为 100% 不变。
 */
@Injectable()
export class WorkbenchWakeService extends WakeHub implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(WorkbenchWakeService.name);
  private dedicatedClient: PostgresLikeClient | null = null;
  private handles: PostgresListenHandle[] = [];
  private destroyed = false;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private retryAttempt = 0;

  constructor(@Optional() @Inject(DRIZZLE_DATABASE) private readonly db?: PostgresJsDatabase) {
    super();
  }

  onModuleInit(): void {
    if (!this.db) return;
    if (this.isPgliteDb()) return;
    this.setExternalPublisher((channel: string, payload: string) => {
      if (!this.db || !this.isCrossPodActive()) return;
      void this.db
        .execute(sql`select pg_notify(${channel}, ${payload})`)
        .catch(() => undefined);
    });
    void this.connectListen();
  }

  async onModuleDestroy(): Promise<void> {
    this.destroyed = true;
    this.setCrossPodActive(false);
    this.setExternalPublisher(null);
    if (this.retryTimer) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    const hs = this.handles;
    this.handles = [];
    for (const h of hs) {
      try {
        await h.unlisten();
      } catch {
        // ignore
      }
    }
    if (this.dedicatedClient?.end) {
      try {
        await this.dedicatedClient.end();
      } catch {
        // ignore
      }
      this.dedicatedClient = null;
    }
  }

  private isPgliteDb(): boolean {
    const raw = this.db as unknown as { kind?: unknown; $client?: unknown } | undefined;
    return raw?.kind === 'pglite';
  }

  private pgConnectionUrl(): string {
    return (
      process.env.DATABASE_URL ||
      process.env.PG_CONNECTION_STRING ||
      process.env.SUPABASE_DB_URL ||
      process.env.POSTGRES_URL ||
      ''
    ).trim();
  }

  private async resolveListenClient(): Promise<PostgresLikeClient | null> {
    // 1) 优先探测 Drizzle 注入的 postgres.js 底层连接（妙搭与外部 PG 均可能存在）
    const raw = this.db as unknown as { $client?: PostgresLikeClient } | undefined;
    if (raw?.$client && typeof raw.$client.listen === 'function') {
      return raw.$client;
    }
    // 2) 若环境变量提供了 Postgres 连接串，则建独立单连接监听客户端
    const url = this.pgConnectionUrl();
    if (!url || !/^postgres(?:ql)?:\/\//iu.test(url)) return null;
    try {
      const { default: postgres } = await import('postgres');
      const client = postgres(url, {
        max: 1,
        idle_timeout: 0,
        onnotice: () => undefined,
        onclose: () => {
          if (!this.destroyed) {
            this.setCrossPodActive(false);
            this.scheduleReconnect();
          }
        },
      }) as unknown as PostgresLikeClient;
      this.dedicatedClient = client;
      return client;
    } catch {
      return null;
    }
  }

  private scheduleReconnect(): void {
    if (this.destroyed || this.retryTimer) return;
    const delayMs = Math.min(30_000, 1000 * 2 ** Math.min(this.retryAttempt, 5));
    this.retryAttempt += 1;
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      void this.connectListen();
    }, delayMs);
    this.retryTimer.unref?.();
  }

  private async connectListen(): Promise<void> {
    if (this.destroyed) return;
    try {
      const client = await this.resolveListenClient();
      if (!client || typeof client.listen !== 'function') return;
      const h1 = await client.listen(
        PG_CHANNEL_INBOX,
        () => this.handleRemoteInbox(),
        () => {
          this.retryAttempt = 0;
          this.setCrossPodActive(true);
        },
      );
      const h2 = await client.listen(PG_CHANNEL_ACK, (payload: string) => this.handleRemoteAck(payload));
      const h3 = await client.listen(PG_CHANNEL_EXEC, (payload: string) => this.handleRemoteExec(payload));
      const h4 = await client.listen(PG_CHANNEL_LIVE, (payload: string) => this.handleRemoteLive(payload));
      this.handles = [h1, h2, h3, h4];
      this.retryAttempt = 0;
      this.setCrossPodActive(true);
      this.logger.log('已开启 PG LISTEN/NOTIFY 跨副本唤醒（covey_inbox / covey_ack / covey_exec / covey_live）');
    } catch (e) {
      this.setCrossPodActive(false);
      this.logger.warn(`PG LISTEN/NOTIFY 初始化失败，自动降级为轮询兜底：${e instanceof Error ? e.message : String(e)}`);
      this.scheduleReconnect();
    }
  }
}
