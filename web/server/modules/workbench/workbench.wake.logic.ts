/** 有同进程唤醒时，长轮询没被叫醒也要隔这么久查一次库（T86 体检 #19b）：叫不醒的写入（别的进程、自托管的登录请求）靠它兜底；
 * 以前不管叫没叫醒，每 400ms（收件箱）、250ms（等回执）都查一次 */
export const WAKE_FALLBACK_MS = 2000;

export interface AckSnapshot {
  state: 'done' | 'failed';
  message: string;
}

/**
 * 纯内存同进程唤醒内核（无装饰器，可直接被 Node Type Stripping 单测加载）：
 * - notifyInbox / waitForInboxSince：基于单调代次唤醒挂起的 /openapi/sync/inbox 长轮询；
 * - notifyAck / waitForAck：基于 op_id 唤醒挂起的 /api/outbox 或 /api/outbox/:opId 等待。
 */
export class WakeHub {
  private gen = 0;
  private readonly inboxWaiters = new Set<(gen: number) => void>();
  private readonly ackWaiters = new Map<string, Set<(snap: AckSnapshot) => void>>();
  private readonly recentAcks = new Map<string, { snap: AckSnapshot; at: number }>();

  generation(): number {
    return this.gen;
  }

  notifyInbox(): void {
    this.gen += 1;
    const current = this.gen;
    for (const fn of Array.from(this.inboxWaiters)) fn(current);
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

  notifyAck(opId: string, snap: AckSnapshot): void {
    const now = Date.now();
    this.recentAcks.set(opId, { snap, at: now });
    if (this.recentAcks.size > 512) {
      for (const [k, v] of this.recentAcks) {
        if (now - v.at > 30000) this.recentAcks.delete(k);
      }
    }
    const set = this.ackWaiters.get(opId);
    if (!set) return;
    this.ackWaiters.delete(opId);
    for (const fn of Array.from(set)) fn(snap);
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
      const onAck = (snap: AckSnapshot): void => done(snap);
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
}
