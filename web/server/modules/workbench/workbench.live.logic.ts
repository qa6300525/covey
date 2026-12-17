import { mergeLiveUsage } from '@shared/usage';
/**
 * v63 Wave 3 TurnLive 纯逻辑层（无 Nest 装饰器，可直接被 Node Type Stripping 单测加载）：
 * - TurnLiveStore：进程内热缓存、单调 live_seq/sync_seq 乱序防护、delta_text_offset 增量拼接、
 *   delta_events / delta_steps 去重合并与 TTL 淘汰；
 * - mergeLiveIntoTurn：将内存热态叠加到 TurnView（供 SSE 首包、/turns 常规与 ?live_only=1 降级轮询共用）；
 * - SSE 帧格式化。
 */
import type {
  LiveProcessEvent,
  LiveStageObject,
  StepView,
  TurnLiveItem,
  TurnLiveMetrics,
  TurnLiveSseEvent,
  TurnView,
} from '@shared/api.interface';
import { parseLiveStage, toLiveStageObject } from '@shared/liveStage';

export const LIVE_CAPABILITIES = ['turn_live', 'sse_v1'] as const;
export const SSE_HEARTBEAT_MS = 15_000;
export const SSE_RECONNECT_MIN_MS = 55_000;
export const SSE_RECONNECT_MAX_MS = 120_000;
export const SSE_DEFAULT_MAX_AGE_MS = 90_000;
export const LIVE_PERSIST_INTERVAL_MS = 1500;
export const LIVE_STATE_TTL_MS = 10 * 60_000;
const MAX_BODY_CHARS = 64 * 1024;
const MAX_LIVE_EVENTS = 64;
const MAX_LIVE_STEPS = 80;

export interface LiveTurnRecord {
  node: string;
  topic_key: string;
  turn_key: string;
  turn_seq: number;
  job_id: string | null;
  live_seq: number;
  sync_seq: number;
  status: string;
  live_stage?: LiveStageObject;
  heartbeat_at: number | null;
  process_alive: boolean;
  ttft_ms: number | null;
  retry: LiveStageObject['retry'] | null;
  failover: LiveStageObject['failover'] | null;
  reasoning_preview: string;
  reasoning_chars: number;
  body: string;
  events: LiveProcessEvent[];
  steps: StepView[];
  metrics: TurnLiveMetrics;
  updated_at: number;
  dirty: boolean;
  last_persisted_at: number;
}

export interface IngestResult {
  accepted: boolean;
  record: LiveTurnRecord | null;
  sseEvent: TurnLiveSseEvent | null;
  stageChanged: boolean;
  terminal: boolean;
}

function stableTextHash(s: string): string {
  let h = 2166136261;
  const n = Math.min(s.length, 64);
  for (let i = 0; i < n; i += 1) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0).toString(36);
}

function eventKey(e: LiveProcessEvent): string {
  if (e.id) return `id:${e.id}`;
  if (typeof e.seq === 'number') return `seq:${e.kind}:${e.seq}`;
  return `ts:${e.kind}:${Math.round(e.ts * 10)}:${stableTextHash(e.text)}`;
}

function maxEventTs(list: LiveProcessEvent[]): number {
  let best = 0;
  for (const e of list) {
    if (typeof e.ts === 'number' && e.ts > best) best = e.ts;
  }
  return best;
}

function mergeEvents(prev: LiveProcessEvent[], incoming: LiveProcessEvent[]): LiveProcessEvent[] {
  if (!incoming.length) return prev;
  // 若旧窗口回退到达（整窗重启编号 seq===1，但最新时间戳比现有窗口更旧），拒绝倒退
  if (incoming[0].seq === 1) {
    if (prev.length > 0) {
      const prevMax = maxEventTs(prev);
      const incMax = maxEventTs(incoming);
      if (incMax > 0 && prevMax > 0 && incMax < prevMax - 0.5 && incoming.length <= prev.length) {
        return prev;
      }
      if (!(prev.length > incoming.length && prev[0].ts === incoming[0].ts)) {
        return incoming.slice();
      }
    } else {
      return incoming.slice();
    }
  }
  const out = prev.slice();
  const idx = new Map<string, number>();
  for (let i = 0; i < out.length; i += 1) idx.set(eventKey(out[i]), i);
  for (const ev of incoming) {
    if (!ev || typeof ev.text !== 'string') continue;
    const k = eventKey(ev);
    const hit = idx.get(k);
    if (hit !== undefined) {
      out[hit] = { ...out[hit], ...ev };
    } else {
      idx.set(k, out.length);
      out.push(ev);
    }
  }
  return out.length > MAX_LIVE_EVENTS ? out.slice(-MAX_LIVE_EVENTS) : out;
}

function stepId(s: StepView, fallbackIdx: number): string {
  if (s.id) return `id:${s.id}`;
  return `k:${s.kind}:${s.started_at ?? fallbackIdx}:${s.label.slice(0, 32)}`;
}

function mergeSteps(prev: StepView[], incoming: StepView[]): StepView[] {
  if (!incoming.length) return prev;
  const out = prev.slice();
  const idx = new Map<string, number>();
  for (let i = 0; i < out.length; i += 1) idx.set(stepId(out[i], i), i);
  let appended = false;
  for (let i = 0; i < incoming.length; i += 1) {
    const s = incoming[i];
    if (!s || typeof s.label !== 'string') continue;
    const k = stepId(s, out.length + i);
    const hit = idx.get(k);
    if (hit !== undefined) {
      out[hit] = { ...out[hit], ...s };
    } else {
      idx.set(k, out.length);
      out.push(s);
      appended = true;
    }
  }
  // 乱序增量步先于全量步到达时按 started_at 保序，避免 slice(-MAX_LIVE_STEPS) 裁掉排在头部的最新步
  if (appended && out.length > 1) {
    let outOfOrder = false;
    for (let i = 1; i < out.length; i += 1) {
      const a = out[i - 1].started_at ?? 0;
      const b = out[i].started_at ?? 0;
      if (a > 0 && b > 0 && a > b) {
        outOfOrder = true;
        break;
      }
    }
    if (outOfOrder) {
      out.sort((a, b) => (a.started_at ?? 0) - (b.started_at ?? 0));
    }
  }
  return out.length > MAX_LIVE_STEPS ? out.slice(-MAX_LIVE_STEPS) : out;
}

function clipStr(s: string): string {
  return s.length > MAX_BODY_CHARS ? s.slice(-MAX_BODY_CHARS) : s;
}

export class TurnLiveStore {
  private readonly records = new Map<string, LiveTurnRecord>();
  private readonly now: () => number;

  constructor(now: () => number = () => Date.now()) {
    this.now = now;
  }

  get(topicKey: string): LiveTurnRecord | null {
    const rec = this.records.get(topicKey);
    if (!rec) return null;
    if (this.now() - rec.updated_at > LIVE_STATE_TTL_MS) {
      this.records.delete(topicKey);
      return null;
    }
    return rec;
  }

  size(): number {
    return this.records.size;
  }

  prune(): void {
    const t = this.now();
    for (const [k, v] of this.records) {
      if (t - v.updated_at > LIVE_STATE_TTL_MS) this.records.delete(k);
    }
  }

  ingest(item: TurnLiveItem, node = '', syncSeq = 0): IngestResult {
    const topicKey = typeof item.topic_key === 'string' ? item.topic_key.trim() : '';
    const turnSeq = typeof item.turn_seq === 'number' && Number.isFinite(item.turn_seq) ? Math.floor(item.turn_seq) : -1;
    const liveSeq = typeof item.live_seq === 'number' && Number.isFinite(item.live_seq) ? Math.floor(item.live_seq) : -1;
    if (!topicKey || turnSeq < 0 || liveSeq < 0) {
      return { accepted: false, record: null, sseEvent: null, stageChanged: false, terminal: false };
    }

    const existing = this.records.get(topicKey);
    const sameJob = Boolean(existing && item.job_id && existing.job_id && item.job_id === existing.job_id);
    // 乱序防护：同轮次忽略旧 live_seq；跨轮次忽略更小 turn_seq（同 job 因排队撤销改号下移时放行）；同 live_seq 按 sync_seq 过滤旧帧
    if (existing) {
      if (turnSeq < existing.turn_seq && !sameJob) {
        return { accepted: false, record: existing, sseEvent: null, stageChanged: false, terminal: false };
      }
      if (turnSeq === existing.turn_seq || sameJob) {
        if (liveSeq < existing.live_seq) {
          return { accepted: false, record: existing, sseEvent: null, stageChanged: false, terminal: false };
        }
        if (liveSeq === existing.live_seq && syncSeq > 0 && existing.sync_seq > 0 && syncSeq < existing.sync_seq) {
          return { accepted: false, record: existing, sseEvent: null, stageChanged: false, terminal: false };
        }
      }
    }

    const sameTurn = Boolean(existing && (existing.turn_seq === turnSeq || sameJob));
    const prevStageCode = sameTurn ? existing?.live_stage?.code : undefined;

    const rawStage = item.live_stage ?? item.stage;
    const parsedStage = parseLiveStage(rawStage, {
      stageSince: item.stage_since,
      heartbeatAt: item.heartbeat_at,
      processAlive: item.process_alive,
      ttftMs: item.ttft_ms,
      retry: item.retry,
      failover: item.failover,
      activeStep: item.active_step,
      reasoningPreview: item.reasoning_preview,
      reasoningChars: item.reasoning_chars,
      redacted: item.redacted,
    });
    const nextStageObj: LiveStageObject | undefined = parsedStage
      ? toLiveStageObject(parsedStage)
      : sameTurn
        ? existing?.live_stage
        : undefined;

    let body = sameTurn && existing ? existing.body : '';
    let resync = false;
    let suppressedEmptyFullText = false;
    const incomingStatus = typeof item.status === 'string' && item.status ? item.status : (sameTurn && existing ? existing.status : 'running');
    const incomingTerminal = incomingStatus !== 'running' && incomingStatus !== 'waiting';
    if (typeof item.full_text === 'string') {
      // 护栏：工具调用清零 live-text.txt 下发 full_text: "" 时，不擦除运行中已有的非空正文，防止闪空跳动
      if (item.full_text === '' && body.length > 0 && !incomingTerminal) {
        suppressedEmptyFullText = true;
      } else {
        body = clipStr(item.full_text);
      }
    } else if (typeof item.delta_text === 'string' && item.delta_text.length > 0) {
      const offset = typeof item.delta_text_offset === 'number' && Number.isFinite(item.delta_text_offset)
        ? Math.max(0, Math.floor(item.delta_text_offset))
        : body.length;
      if (offset === body.length) {
        body = clipStr(body + item.delta_text);
      } else if (offset < body.length) {
        body = clipStr(body.slice(0, offset) + item.delta_text);
      } else {
        // 文本 offset 出现跳段：仍追拼并标 resync，通知前端必要时拉一次完整 /turns 校对
        body = clipStr(body + item.delta_text);
        resync = true;
      }
    }

    const deltaEvents = Array.isArray(item.delta_events) ? item.delta_events : [];
    const deltaSteps = Array.isArray(item.delta_steps) ? item.delta_steps : [];
    const nextEvents = mergeEvents(sameTurn && existing ? existing.events : [], deltaEvents);
    const nextSteps = mergeSteps(sameTurn && existing ? existing.steps : [], deltaSteps);
    const nextMetrics: TurnLiveMetrics = {
      ...(sameTurn && existing ? existing.metrics : {}),
      ...(item.metrics ?? {}),
    };
    const nextStatus = typeof item.status === 'string' && item.status ? item.status : (sameTurn && existing ? existing.status : 'running');
    const terminal = nextStatus !== 'running' && nextStatus !== 'waiting';
    const nowMs = this.now();

    const record: LiveTurnRecord = {
      node: node || (sameTurn && existing ? existing.node : ''),
      topic_key: topicKey,
      turn_key: (typeof item.turn_key === 'string' && item.turn_key) || (sameTurn && existing ? existing.turn_key : `${topicKey}:${turnSeq}`),
      turn_seq: turnSeq,
      job_id: item.job_id !== undefined ? item.job_id : (sameTurn && existing ? existing.job_id : null),
      live_seq: liveSeq,
      sync_seq: syncSeq > 0 ? syncSeq : (sameTurn && existing ? existing.sync_seq : 0),
      status: nextStatus,
      ...(nextStageObj ? { live_stage: nextStageObj } : {}),
      heartbeat_at: typeof item.heartbeat_at === 'number' ? item.heartbeat_at : (nextStageObj?.heartbeat_at ?? (sameTurn && existing ? existing.heartbeat_at : nowMs / 1000)),
      process_alive: typeof item.process_alive === 'boolean' ? item.process_alive : (nextStageObj?.process_alive ?? (sameTurn && existing ? existing.process_alive : true)),
      ttft_ms: item.ttft_ms !== undefined ? item.ttft_ms : (nextMetrics.ttft_ms ?? (sameTurn && existing ? existing.ttft_ms : null)),
      retry: item.retry !== undefined ? item.retry : (nextStageObj?.retry ?? (sameTurn && existing ? existing.retry : null)),
      failover: item.failover !== undefined ? item.failover : (nextStageObj?.failover ?? (sameTurn && existing ? existing.failover : null)),
      reasoning_preview: typeof item.reasoning_preview === 'string'
        ? item.reasoning_preview
        : (nextStageObj?.reasoning_preview ?? (sameTurn && existing ? existing.reasoning_preview : '')),
      reasoning_chars: typeof item.reasoning_chars === 'number'
        ? item.reasoning_chars
        : (nextStageObj?.reasoning_chars ?? (sameTurn && existing ? existing.reasoning_chars : 0)),
      body,
      events: nextEvents,
      steps: nextSteps,
      metrics: nextMetrics,
      updated_at: nowMs,
      dirty: true,
      last_persisted_at: sameTurn && existing ? existing.last_persisted_at : 0,
    };

    this.records.set(topicKey, record);
    if (this.records.size > 256) this.prune();

    const stageChanged = Boolean(nextStageObj?.code && nextStageObj.code !== prevStageCode);
    const sseEvent: TurnLiveSseEvent = {
      topic_key: record.topic_key,
      turn_key: record.turn_key,
      turn_seq: record.turn_seq,
      job_id: record.job_id,
      live_seq: record.live_seq,
      ...(record.live_stage ? { live_stage: record.live_stage } : {}),
      heartbeat_at: record.heartbeat_at,
      process_alive: record.process_alive,
      ttft_ms: record.ttft_ms,
      retry: record.retry,
      failover: record.failover,
      ...(record.reasoning_preview ? { reasoning_preview: record.reasoning_preview } : {}),
      ...(record.reasoning_chars > 0 ? { reasoning_chars: record.reasoning_chars } : {}),
      ...(typeof item.full_text === 'string' && !suppressedEmptyFullText
        ? { full_text: record.body }
        : typeof item.delta_text === 'string' && item.delta_text.length > 0
          ? { delta_text_offset: item.delta_text_offset ?? Math.max(0, record.body.length - item.delta_text.length), delta_text: item.delta_text }
          : {}),
      ...(deltaEvents.length ? { delta_events: deltaEvents } : {}),
      ...(deltaSteps.length ? { delta_steps: deltaSteps } : {}),
      ...(Object.keys(record.metrics).length ? { metrics: record.metrics } : {}),
      status: record.status,
      ...(resync ? { resync: true } : {}),
    };

    return { accepted: true, record, sseEvent, stageChanged, terminal };
  }

  snapshotEvent(topicKey: string): TurnLiveSseEvent | null {
    const r = this.get(topicKey);
    if (!r) return null;
    return {
      topic_key: r.topic_key,
      turn_key: r.turn_key,
      turn_seq: r.turn_seq,
      job_id: r.job_id,
      live_seq: r.live_seq,
      ...(r.live_stage ? { live_stage: r.live_stage } : {}),
      heartbeat_at: r.heartbeat_at,
      process_alive: r.process_alive,
      ttft_ms: r.ttft_ms,
      retry: r.retry,
      failover: r.failover,
      ...(r.reasoning_preview ? { reasoning_preview: r.reasoning_preview } : {}),
      ...(r.reasoning_chars > 0 ? { reasoning_chars: r.reasoning_chars } : {}),
      ...(r.body ? { full_text: r.body } : {}),
      ...(r.events.length ? { delta_events: r.events } : {}),
      ...(r.steps.length ? { delta_steps: r.steps } : {}),
      ...(Object.keys(r.metrics).length ? { metrics: r.metrics } : {}),
      status: r.status,
    };
  }

  markDone(topicKey: string, turnSeq: number, status = 'done'): void {
    const existing = this.records.get(topicKey);
    if (!existing) return;
    if (turnSeq >= existing.turn_seq) {
      existing.status = status;
      existing.dirty = false;
      this.records.delete(topicKey);
    }
  }

  markPersisted(topicKey: string, liveSeq: number): void {
    const existing = this.records.get(topicKey);
    if (!existing) return;
    if (existing.live_seq <= liveSeq) {
      existing.dirty = false;
      existing.last_persisted_at = this.now();
    }
  }
}

export function mergeLiveIntoTurn(turn: TurnView, live: LiveTurnRecord | null | undefined): TurnView {
  if (!live) return turn;
  const seqMatches = live.turn_seq === turn.seq;
  const jobMatches = Boolean(live.job_id && turn.job_id && live.job_id === turn.job_id && turn.role === 'agent');
  if (!seqMatches && !jobMatches) return turn;
  if (turn.status !== 'running' && turn.status !== 'waiting') return turn;
  const curSeq = typeof turn.live_seq === 'number' ? turn.live_seq : -1;
  if (curSeq > live.live_seq) return turn;
  const m = live.metrics;
  const usage = mergeLiveUsage(turn.usage, m);
  const context = (typeof m.context_used === 'number' && typeof m.context_limit === 'number')
    ? { used: m.context_used, limit: m.context_limit }
    : turn.context;
  const speed = typeof m.tps === 'number' ? m.tps : (typeof m.speed === 'number' ? m.speed : turn.speed);
  const seconds = typeof m.elapsed_s === 'number' ? m.elapsed_s : turn.seconds;
  return {
    ...turn,
    body: live.body.length >= turn.body.length ? live.body : turn.body,
    steps: live.steps.length ? mergeSteps(turn.steps ?? [], live.steps) : turn.steps,
    live_events: live.events.length ? mergeEvents(turn.live_events ?? [], live.events) : turn.live_events,
    ...(live.live_stage ? { live_stage: live.live_stage } : {}),
    live_seq: live.live_seq,
    heartbeat_at: live.heartbeat_at,
    process_alive: live.process_alive,
    ...(live.ttft_ms !== null ? { ttft_ms: live.ttft_ms } : {}),
    ...(live.retry ? { retry: live.retry } : {}),
    ...(live.failover ? { failover: live.failover } : {}),
    ...(live.reasoning_preview ? { reasoning_preview: live.reasoning_preview } : {}),
    ...(live.reasoning_chars > 0 ? { reasoning_chars: live.reasoning_chars } : {}),
    ...(usage ? { usage } : {}),
    ...(context ? { context } : {}),
    ...(speed !== undefined ? { speed } : {}),
    ...(seconds !== undefined ? { seconds } : {}),
  };
}

export function formatSseFrame(event: string, data: unknown, id?: string): string {
  const lines: string[] = [];
  if (id) lines.push(`id: ${id}`);
  lines.push(`event: ${event}`);
  const raw = JSON.stringify(data);
  lines.push(`data: ${raw}`);
  return `${lines.join('\n')}\n\n`;
}

export function formatSsePing(ts = Date.now()): string {
  return `: ping ${ts}\n\n`;
}
