/** 有同进程唤醒时，长轮询没被叫醒也要隔这么久查一次库（T86 体检 #19b）：叫不醒的写入（别的进程、自托管的登录请求）靠它兜底；
 * 以前不管叫没叫醒，每 400ms（收件箱）、250ms（等回执）都查一次 */
export const WAKE_FALLBACK_MS = 2000;
/** PG LISTEN/NOTIFY 跨实例在线时可放宽兜底查库间隔，大幅减少空闲长轮询 DB QPS */
export const WAKE_PG_FALLBACK_MS = 5000;

export const PG_CHANNEL_INBOX = 'covey_inbox';
export const PG_CHANNEL_ACK = 'covey_ack';
export const PG_CHANNEL_EXEC = 'covey_exec';
export const PG_CHANNEL_LIVE = 'covey_live';

export interface LiveWakeSignal {
  /** topic_key */
  t: string;
  /** turn_seq */
  seq: number;
  /** live_seq */
  lseq: number;
  /** normalized stage code or done */
  st: string;
}

export interface AckSnapshot {
  state: 'done' | 'failed';
  message: string;
}

export interface ExecWakeEvent {
  kind: 'node' | 'call';
  key: string;
}

export type ExternalWakePublisher = (channel: string, payload: string) => void;

/**
 * 进程内 + 跨实例（PG LISTEN/NOTIFY）混合唤醒内核（无装饰器，可直接被 Node Type Stripping 单测加载）：
 * - notifyInbox / waitForInboxSince：基于单调代次唤醒挂起的 /openapi/sync/inbox 长轮询；
 * - notifyAck / waitForAck：基于 op_id 唤醒挂起的 /api/outbox 或 /api/outbox/:opId 等待；
 * - notifyExec / onExecWake：唤醒挂起的 /openapi/.../exec/poll 与 /exec/result。
 */
export class WakeHub {
  private gen = 0;
  private crossPod = false;
  private publisher: ExternalWakePublisher | null = null;
  private readonly inboxWaiters = new Set<(gen: number) => void>();
  private readonly ackWaiters = new Map<string, Set<(snap: AckSnapshot | null) => void>>();
  private readonly recentAcks = new Map<string, { snap: AckSnapshot; at: number }>();
  private readonly execListeners = new Set<(ev: ExecWakeEvent) => void>();
  private readonly liveListeners = new Set<(sig: LiveWakeSignal) => void>();

  setExternalPublisher(fn: ExternalWakePublisher | null): void {
    this.publisher = fn;
  }

  setCrossPodActive(active: boolean): void {
    this.crossPod = active;
  }

  isCrossPodActive(): boolean {
    return this.crossPod;
  }

  fallbackMs(): number {
    return this.crossPod ? WAKE_PG_FALLBACK_MS : WAKE_FALLBACK_MS;
  }

  generation(): number {
    return this.gen;
  }

  private wakeInboxLocal(): void {
    this.gen += 1;
    const current = this.gen;
    for (const fn of Array.from(this.inboxWaiters)) fn(current);
  }

  notifyInbox(): void {
    this.wakeInboxLocal();
    this.publisher?.(PG_CHANNEL_INBOX, '1');
  }

  /** 来自 PG LISTEN 的远端收件箱通知：仅唤醒本进程 waiters，不再二次回播 */
  handleRemoteInbox(): void {
    this.wakeInboxLocal();
  }

  waitForInboxSince(sinceGen: number, timeoutMs: number, signal?: AbortSignal): Promise<number> {
    if (this.gen > sinceGen) return Promise.resolve(this.gen);
    if (timeoutMs <= 0 || signal?.aborted) return Promise.resolve(this.gen);
    return new Promise<number>((resolve) => {
      let settled = false;
      const done = (nextGen: number): void => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        this.inboxWaiters.delete(onWake);
        signal?.removeEventListener('abort', onAbort);
        resolve(nextGen);
      };
      const onWake = (nextGen: number): void => {
        if (nextGen > sinceGen) done(nextGen);
      };
      const onAbort = (): void => done(this.gen);
      const timer = setTimeout(() => done(this.gen), timeoutMs);
      this.inboxWaiters.add(onWake);
      signal?.addEventListener('abort', onAbort, { once: true });
    });
  }

  private wakeAckLocal(opId: string, snap: AckSnapshot | null): void {
    if (snap) {
      const now = Date.now();
      this.recentAcks.set(opId, { snap, at: now });
      if (this.recentAcks.size > 512) {
        for (const [k, v] of this.recentAcks) {
          if (now - v.at > 30000) this.recentAcks.delete(k);
        }
      }
    }
    const set = this.ackWaiters.get(opId);
    if (!set) return;
    this.ackWaiters.delete(opId);
    for (const fn of Array.from(set)) fn(snap);
  }

  notifyAck(opId: string, snap: AckSnapshot): void {
    this.wakeAckLocal(opId, snap);
    if (!this.publisher) return;
    // PG NOTIFY 单条上限 8000 字节；大回执（如 file_preview 正文）仅广播 opId 触发对端立刻回查一次 DB
    const full = JSON.stringify({ opId, state: snap.state, message: snap.message });
    if (Buffer.byteLength(full, 'utf8') <= 7000) {
      this.publisher(PG_CHANNEL_ACK, full);
    } else {
      this.publisher(PG_CHANNEL_ACK, JSON.stringify({ opId, fetch: true }));
    }
  }

  /** 来自 PG LISTEN 的远端回执通知 */
  handleRemoteAck(rawPayload: string): void {
    try {
      const parsed = JSON.parse(rawPayload) as { opId?: unknown; state?: unknown; message?: unknown; fetch?: unknown };
      const opId = typeof parsed.opId === 'string' ? parsed.opId : '';
      if (!opId) return;
      if (parsed.fetch === true) {
        this.wakeAckLocal(opId, null);
        return;
      }
      if (parsed.state === 'done' || parsed.state === 'failed') {
        this.wakeAckLocal(opId, { state: parsed.state, message: typeof parsed.message === 'string' ? parsed.message : '' });
      }
    } catch {
      // 忽略异常载荷，兜底查库仍可收敛
    }
  }

  peekAck(opId: string): AckSnapshot | null {
    const hit = this.recentAcks.get(opId);
    if (!hit) return null;
    if (Date.now() - hit.at > 30000) {
      this.recentAcks.delete(opId);
      return null;
    }
    return hit.snap;
  }

  waitForAck(opId: string, timeoutMs: number, signal?: AbortSignal): Promise<AckSnapshot | null> {
    const cached = this.peekAck(opId);
    if (cached) return Promise.resolve(cached);
    if (timeoutMs <= 0 || signal?.aborted) return Promise.resolve(null);
    return new Promise<AckSnapshot | null>((resolve) => {
      let settled = false;
      const done = (val: AckSnapshot | null): void => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        const set = this.ackWaiters.get(opId);
        if (set) {
          set.delete(onAck);
          if (set.size === 0) this.ackWaiters.delete(opId);
        }
        signal?.removeEventListener('abort', onAbort);
        resolve(val);
      };
      const onAck = (snap: AckSnapshot | null): void => done(snap);
      const onAbort = (): void => done(null);
      const timer = setTimeout(() => done(null), timeoutMs);
      let set = this.ackWaiters.get(opId);
      if (!set) {
        set = new Set();
        this.ackWaiters.set(opId, set);
      }
      set.add(onAck);
      signal?.addEventListener('abort', onAbort, { once: true });
    });
  }

  onExecWake(fn: (ev: ExecWakeEvent) => void): () => void {
    this.execListeners.add(fn);
    return () => {
      this.execListeners.delete(fn);
    };
  }

  private wakeExecLocal(ev: ExecWakeEvent): void {
    for (const fn of Array.from(this.execListeners)) fn(ev);
  }

  notifyExec(kind: 'node' | 'call', key: string): void {
    if (!key) return;
    this.wakeExecLocal({ kind, key });
    this.publisher?.(PG_CHANNEL_EXEC, JSON.stringify({ kind, key }));
  }

  handleRemoteExec(rawPayload: string): void {
    try {
      const parsed = JSON.parse(rawPayload) as { kind?: unknown; key?: unknown };
      if ((parsed.kind === 'node' || parsed.kind === 'call') && typeof parsed.key === 'string' && parsed.key) {
        this.wakeExecLocal({ kind: parsed.kind, key: parsed.key });
      }
    } catch {
      // 忽略异常载荷
    }
  }

  onLiveWake(fn: (sig: LiveWakeSignal) => void): () => void {
    this.liveListeners.add(fn);
    return () => {
      this.liveListeners.delete(fn);
    };
  }

  private wakeLiveLocal(sig: LiveWakeSignal): void {
    for (const fn of Array.from(this.liveListeners)) fn(sig);
  }

  /** v63：跨 Pod 广播活跃轮次增量信号，载荷严格控制在 160B 内 */
  notifyLive(sig: LiveWakeSignal): void {
    if (!sig.t) return;
    const compact: LiveWakeSignal = {
      t: sig.t.slice(0, 96),
      seq: Math.max(0, Math.floor(sig.seq)),
      lseq: Math.max(0, Math.floor(sig.lseq)),
      st: sig.st.slice(0, 24),
    };
    this.wakeLiveLocal(compact);
    if (!this.publisher) return;
    const payload = JSON.stringify(compact);
    if (Buffer.byteLength(payload, 'utf8') <= 160) {
      this.publisher(PG_CHANNEL_LIVE, payload);
    }
  }

  handleRemoteLive(rawPayload: string): void {
    try {
      const p = JSON.parse(rawPayload) as { t?: unknown; seq?: unknown; lseq?: unknown; st?: unknown };
      if (typeof p.t === 'string' && p.t && typeof p.seq === 'number' && typeof p.lseq === 'number') {
        this.wakeLiveLocal({
          t: p.t,
          seq: p.seq,
          lseq: p.lseq,
          st: typeof p.st === 'string' ? p.st : '',
        });
      }
    } catch {
      // 忽略异常载荷
    }
  }
}
