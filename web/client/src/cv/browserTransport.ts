/**
 * 开发机直连实时通道客户端：
 * 1. 先探测 GET http://127.0.0.1:<port>/hello 分清「端口没转发」与「令牌失效」；
 * 2. 经 ws://127.0.0.1:<port>/live?ticket=<ticket> 建连，收二进制 JPEG 帧逐帧 ack、收实时状态与续约令牌；
 * 3. 命令带自增 id 按序发送，done 回执自动回传 copied 剪贴板文本。
 */
import type { BrowserControl, BrowserRequest } from '@shared/api.interface';
import {
  controlFromLiveDrive,
  parseLiveFramePacket,
  type ParsedLiveFrame,
} from './browserModel';

export interface HelloProbeResult {
  reachable: boolean;
  port: number;
  rttMs: number;
  error?: string;
}

export interface LiveStatePush {
  page: boolean;
  url: string;
  title: string;
  control: BrowserControl;
  drive: 'free' | 'harness' | 'human';
  requests: BrowserRequest[];
  request: BrowserRequest | null;
  warned: boolean;
  returnsIn: number | null;
}

export interface LiveCommandReply {
  ok: boolean;
  copied?: string;
  error?: string;
  [k: string]: unknown;
}

export interface LiveClientCallbacks {
  onOpen: (rttMs: number) => void;
  onClose: (reason: { wasOpen: boolean; code: number }) => void;
  onFrame: (frame: ParsedLiveFrame) => Promise<void> | void;
  onState: (state: LiveStatePush) => void;
  onTicket: (ticket: string, expiresAt: number) => void;
  onCopied: (text: string) => void;
  onCommandError: (message: string) => void;
}

const HELLO_TIMEOUT_MS = 1500;
const COMMAND_TIMEOUT_MS = 15000;

/** 探测开发机回环端口是否已转发到本地（分清“未配直连”和“令牌不对”） */
export async function probeLiveHello(
  port: number,
  opts: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<HelloProbeResult> {
  if (!Number.isInteger(port) || port <= 0 || port > 65535 || typeof fetch !== 'function') {
    return { reachable: false, port: port || 0, rttMs: 0, error: '无效端口' };
  }
  const ctrl = new AbortController();
  const timeoutMs: number = opts.timeoutMs ?? HELLO_TIMEOUT_MS;
  const timer = globalThis.setTimeout(() => ctrl.abort(), timeoutMs);
  const onParentAbort = (): void => ctrl.abort();
  opts.signal?.addEventListener('abort', onParentAbort, { once: true });
  const startedAt: number = Date.now();
  try {
    const res = await fetch(`http://127.0.0.1:${port}/hello`, {
      method: 'GET',
      mode: 'cors',
      credentials: 'omit',
      cache: 'no-store',
      signal: ctrl.signal,
    });
    if (!res.ok) {
      return { reachable: false, port, rttMs: Date.now() - startedAt, error: `HTTP ${res.status}` };
    }
    const body = (await res.json()) as { ok?: unknown; port?: unknown };
    const ok: boolean = body?.ok === true;
    return {
      reachable: ok,
      port: typeof body?.port === 'number' && body.port > 0 ? body.port : port,
      rttMs: Math.max(1, Date.now() - startedAt),
      ...(ok ? {} : { error: '探测响应异常' }),
    };
  } catch (err: unknown) {
    return {
      reachable: false,
      port,
      rttMs: Date.now() - startedAt,
      error: err instanceof Error ? err.message : '连不上直连端口',
    };
  } finally {
    globalThis.clearTimeout(timer);
    opts.signal?.removeEventListener('abort', onParentAbort);
  }
}

interface PendingCmd {
  resolve: (reply: LiveCommandReply) => void;
  timer: ReturnType<typeof setTimeout>;
}

/** 一条直连 WebSocket 连接实例：自动串行 ack 帧、派发状态与带回执命令 */
export class BrowserLiveConnection {
  private ws: WebSocket | null = null;
  private opened = false;
  private closed = false;
  private nextId = 1;
  private readonly pending = new Map<number, PendingCmd>();
  private drawChain: Promise<void> = Promise.resolve();
  private readonly startedAt: number = Date.now();

  constructor(
    private readonly port: number,
    private readonly ticket: string,
    private readonly cb: LiveClientCallbacks,
  ) {
    const ws = new WebSocket(`ws://127.0.0.1:${port}/live?ticket=${encodeURIComponent(ticket)}`);
    ws.binaryType = 'arraybuffer';
    this.ws = ws;

    ws.onopen = (): void => {
      if (this.closed) {
        ws.close();
        return;
      }
      this.opened = true;
      this.cb.onOpen(Math.max(1, Date.now() - this.startedAt));
    };

    ws.onmessage = (ev: MessageEvent): void => {
      if (this.closed) return;
      if (ev.data instanceof ArrayBuffer) {
        const parsed = parseLiveFramePacket(ev.data);
        if (!parsed) return;
        this.drawChain = this.drawChain
          .then(() => this.cb.onFrame(parsed))
          .catch(() => undefined)
          .finally(() => {
            if (!this.closed && this.ws && this.ws.readyState === WebSocket.OPEN) {
              this.ws.send(JSON.stringify({ t: 'ack', seq: parsed.seq }));
            }
          });
        return;
      }
      if (typeof ev.data !== 'string') return;
      this.handleJson(ev.data);
    };

    ws.onclose = (ev: CloseEvent): void => {
      if (this.closed) return;
      const wasOpen: boolean = this.opened;
      this.closed = true;
      this.rejectPending('直连通道已断开');
      this.cb.onClose({ wasOpen, code: ev.code });
    };

    ws.onerror = (): void => {
      // 浏览器紧随其后必发 onclose，统一在 onclose 收口
    };
  }

  get isOpen(): boolean {
    return !this.closed && this.ws !== null && this.ws.readyState === WebSocket.OPEN;
  }

  sendCommand(payload: Record<string, unknown>): Promise<LiveCommandReply> {
    if (!this.isOpen || !this.ws) {
      return Promise.resolve({ ok: false, error: '直连通道尚未就绪' });
    }
    const id: number = this.nextId;
    this.nextId += 1;
    return new Promise<LiveCommandReply>((resolve) => {
      const timer = globalThis.setTimeout(() => {
        this.pending.delete(id);
        resolve({ ok: false, error: '直连操作超时' });
      }, COMMAND_TIMEOUT_MS);
      this.pending.set(id, { resolve, timer });
      try {
        this.ws?.send(JSON.stringify({ id, ...payload }));
      } catch (err: unknown) {
        globalThis.clearTimeout(timer);
        this.pending.delete(id);
        resolve({ ok: false, error: err instanceof Error ? err.message : '发送失败' });
      }
    });
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.rejectPending('连接已关闭');
    try {
      this.ws?.close();
    } catch {
      /* 忽略关闭时的竞态错误 */
    }
    this.ws = null;
  }

  private rejectPending(error: string): void {
    for (const [id, entry] of this.pending) {
      globalThis.clearTimeout(entry.timer);
      entry.resolve({ ok: false, error });
      this.pending.delete(id);
    }
  }

  private handleJson(raw: string): void {
    let msg: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return;
      msg = parsed as Record<string, unknown>;
    } catch {
      return;
    }
    const kind = msg.t;
    if (kind === 'ticket' && typeof msg.ticket === 'string' && msg.ticket) {
      const exp: number = typeof msg.expires_at === 'number' ? msg.expires_at : 0;
      this.cb.onTicket(msg.ticket, exp);
      return;
    }
    if (kind === 'state') {
      const driveRaw = msg.drive && typeof msg.drive === 'object' ? (msg.drive as Record<string, unknown>) : null;
      const rawReqs: unknown[] = Array.isArray(driveRaw?.requests) ? driveRaw.requests : [];
      const requests: BrowserRequest[] = [];
      for (const item of rawReqs) {
        if (!item || typeof item !== 'object') continue;
        const r = item as Record<string, unknown>;
        if (typeof r.id === 'string' && (r.kind === 'handoff' || r.kind === 'confirm')) {
          requests.push({ id: r.id, kind: r.kind, reason: typeof r.reason === 'string' ? r.reason : '' });
        }
      }
      const rawDriveState: string = typeof driveRaw?.state === 'string' ? driveRaw.state : 'free';
      const drive: LiveStatePush['drive'] = rawDriveState === 'human' || rawDriveState === 'harness' ? rawDriveState : 'free';
      const warned: boolean = driveRaw?.warned === true;
      const returnsIn: number | null = warned && typeof driveRaw?.returns_in === 'number' && Number.isFinite(driveRaw.returns_in)
        ? Math.max(0, Math.floor(driveRaw.returns_in))
        : null;
      this.cb.onState({
        page: msg.page !== false,
        url: typeof msg.url === 'string' ? msg.url : '',
        title: typeof msg.title === 'string' ? msg.title : '',
        control: controlFromLiveDrive({ state: drive, requests }),
        drive,
        requests,
        request: requests[0] ?? null,
        warned,
        returnsIn,
      });
      return;
    }
    if (kind === 'done') {
      const id: number = typeof msg.id === 'number' ? msg.id : -1;
      const reply: LiveCommandReply = {
        ...msg,
        ok: msg.ok === true,
        ...(typeof msg.copied === 'string' ? { copied: msg.copied } : {}),
        ...(typeof msg.error === 'string' ? { error: msg.error } : {}),
      };
      const entry = this.pending.get(id);
      if (entry) {
        globalThis.clearTimeout(entry.timer);
        this.pending.delete(id);
        entry.resolve(reply);
      }
      if (typeof reply.copied === 'string') {
        this.cb.onCopied(reply.copied);
      }
      if (!reply.ok && reply.error) {
        this.cb.onCommandError(reply.error);
      }
    }
  }
}
