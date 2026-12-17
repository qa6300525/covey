/**
 * v63 Wave 3 浏览器端 SSE 穿透自检、熔断降级状态机与增量帧合入 TurnsResponse 纯逻辑（可直接被 Node 单测加载）。
 */
import type { LiveProcessEvent, StepView, TurnLiveSseEvent, TurnsResponse, TurnView } from '@shared/api.interface';

export const SSE_PROBE_TIMEOUT_MS = 3000;
export const SSE_ERROR_WINDOW_MS = 60_000;
export const SSE_MAX_ERRORS = 3;
export const SSE_COOLDOWN_MS = 5 * 60_000;

export type StreamMode = 'idle' | 'connecting' | 'sse' | 'degraded';

export interface SseBreaker {
  isDegraded: () => boolean;
  noteConnected: () => void;
  noteError: () => boolean;
  noteProbeTimeout: () => boolean;
  reset: () => void;
}

export function createSseBreaker(now: () => number = () => Date.now()): SseBreaker {
  let errorTimestamps: number[] = [];
  let degradedUntil = 0;

  const isDegraded = (): boolean => degradedUntil > now();

  const trip = (): boolean => {
    degradedUntil = now() + SSE_COOLDOWN_MS;
    errorTimestamps = [];
    return true;
  };

  return {
    isDegraded,
    noteConnected(): void {
      errorTimestamps = [];
      degradedUntil = 0;
    },
    noteError(): boolean {
      const t = now();
      errorTimestamps = errorTimestamps.filter((x) => t - x <= SSE_ERROR_WINDOW_MS);
      errorTimestamps.push(t);
      if (errorTimestamps.length >= SSE_MAX_ERRORS) {
        return trip();
      }
      return false;
    },
    noteProbeTimeout(): boolean {
      return trip();
    },
    reset(): void {
      errorTimestamps = [];
      degradedUntil = 0;
    },
  };
}

function eventKey(e: LiveProcessEvent): string {
  if (e.id) return `id:${e.id}`;
  if (typeof e.seq === 'number') return `seq:${e.kind}:${e.seq}`;
  return `ts:${e.kind}:${Math.round(e.ts * 10)}:${e.text.slice(0, 24)}`;
}

export function mergeEvents(prev: readonly LiveProcessEvent[] | undefined, incoming: readonly LiveProcessEvent[] | undefined): LiveProcessEvent[] | undefined {
  if (!incoming?.length) return prev ? [...prev] : undefined;
  // Bridge restarts numbering at 1 when it sends the whole moving window.
  if (incoming[0].seq === 1 && !(prev && prev.length > incoming.length && prev[0].ts === incoming[0].ts)) return [...incoming];
  const out: LiveProcessEvent[] = prev ? [...prev] : [];
  const idx = new Map<string, number>();
  for (let i = 0; i < out.length; i += 1) idx.set(eventKey(out[i]), i);
  for (const ev of incoming) {
    const k = eventKey(ev);
    const hit = idx.get(k);
    if (hit !== undefined) out[hit] = { ...out[hit], ...ev };
    else {
      idx.set(k, out.length);
      out.push(ev);
    }
  }
  return out.length > 64 ? out.slice(-64) : out;
}

function stepKey(s: StepView, fallbackIdx: number): string {
  if (s.id) return `id:${s.id}`;
  return `k:${s.kind}:${s.started_at ?? fallbackIdx}:${s.label.slice(0, 32)}`;
}

export function mergeSteps(prev: readonly StepView[] | undefined, incoming: readonly StepView[] | undefined): StepView[] | undefined {
  if (!incoming?.length) return prev ? [...prev] : undefined;
  const out: StepView[] = prev ? [...prev] : [];
  const idx = new Map<string, number>();
  for (let i = 0; i < out.length; i += 1) idx.set(stepKey(out[i], i), i);
  for (let i = 0; i < incoming.length; i += 1) {
    const s = incoming[i];
    const k = stepKey(s, out.length + i);
    const hit = idx.get(k);
    if (hit !== undefined) out[hit] = { ...out[hit], ...s };
    else {
      idx.set(k, out.length);
      out.push(s);
    }
  }
  return out.length > 80 ? out.slice(-80) : out;
}

export function applyLiveEventToTurns(
  prev: TurnsResponse | undefined,
  ev: TurnLiveSseEvent,
): { next: TurnsResponse | undefined; needResync: boolean } {
  if (!prev || prev.topic.key !== ev.topic_key) return { next: prev, needResync: false };

  let needResync = Boolean(ev.resync);
  const idx = prev.turns.findIndex((t: TurnView) => t.seq === ev.turn_seq && t.role !== 'owner');
  const existing: TurnView | undefined = idx >= 0 ? prev.turns[idx] : undefined;

  // Older bridges used the job id as a turn number. Never append the same reply twice.
  if (!existing && ev.job_id && prev.turns.some((t) => t.role === 'agent' && t.job_id === ev.job_id)) {
    return { next: prev, needResync: false };
  }
  if (existing && (existing.status === 'done' || existing.status === 'failed'
    || (existing.job_id && ev.job_id && existing.job_id !== ev.job_id))) {
    return { next: prev, needResync: false };
  }
  if (existing && typeof existing.live_seq === 'number' && ev.live_seq < existing.live_seq) {
    return { next: prev, needResync: false };
  }

  let nextBody = existing?.body ?? '';
  if (typeof ev.full_text === 'string') {
    nextBody = ev.full_text;
  } else if (typeof ev.delta_text === 'string' && ev.delta_text.length > 0) {
    const offset = typeof ev.delta_text_offset === 'number' ? Math.max(0, ev.delta_text_offset) : nextBody.length;
    if (offset === nextBody.length) {
      nextBody = nextBody + ev.delta_text;
    } else if (offset < nextBody.length) {
      nextBody = nextBody.slice(0, offset) + ev.delta_text;
    } else {
      nextBody = nextBody + ev.delta_text;
      needResync = true;
    }
  }

  const m = ev.metrics;
  const nextUsage = m && (m.output_tokens !== undefined || m.input_tokens !== undefined || m.total_tokens !== undefined)
    ? {
        ...(existing?.usage ?? {}),
        ...(m.input_tokens !== undefined ? { input: m.input_tokens } : {}),
        ...(m.output_tokens !== undefined ? { output: m.output_tokens } : {}),
        ...(m.cache_read_tokens !== undefined ? { cache_read: m.cache_read_tokens } : {}),
        ...(m.total_tokens !== undefined ? { total: m.total_tokens } : {}),
      }
    : existing?.usage;
  const nextContext = m && typeof m.context_used === 'number' && typeof m.context_limit === 'number'
    ? { used: m.context_used, limit: m.context_limit }
    : existing?.context;
  const nextSpeed = m && typeof m.tps === 'number' ? m.tps : m && typeof m.speed === 'number' ? m.speed : existing?.speed;
  const nextSeconds = m && typeof m.elapsed_s === 'number' ? m.elapsed_s : existing?.seconds;

  const updatedTurn: TurnView = {
    ...(existing ?? {
      key: ev.turn_key || `${ev.topic_key}:${ev.turn_seq}`,
      seq: ev.turn_seq,
      role: 'agent',
      status: ev.status || 'running',
      body: '',
      job_id: ev.job_id ?? null,
      started_at: ev.live_stage?.since ?? Date.now() / 1000,
      ended_at: null,
      artifacts: [],
    }),
    status: ev.status || existing?.status || 'running',
    body: nextBody,
    steps: mergeSteps(existing?.steps, ev.delta_steps),
    live_events: mergeEvents(existing?.live_events, ev.delta_events),
    live_seq: ev.live_seq,
    ...(ev.live_stage ? { live_stage: ev.live_stage } : {}),
    ...(ev.heartbeat_at !== undefined ? { heartbeat_at: ev.heartbeat_at } : {}),
    ...(ev.process_alive !== undefined ? { process_alive: ev.process_alive } : {}),
    ...(ev.ttft_ms !== undefined ? { ttft_ms: ev.ttft_ms } : {}),
    ...(ev.retry !== undefined ? { retry: ev.retry } : {}),
    ...(ev.failover !== undefined ? { failover: ev.failover } : {}),
    ...(ev.reasoning_preview !== undefined ? { reasoning_preview: ev.reasoning_preview } : {}),
    ...(ev.reasoning_chars !== undefined ? { reasoning_chars: ev.reasoning_chars } : {}),
    ...(nextUsage ? { usage: nextUsage } : {}),
    ...(nextContext ? { context: nextContext } : {}),
    ...(nextSpeed !== undefined ? { speed: nextSpeed } : {}),
    ...(nextSeconds !== undefined ? { seconds: nextSeconds } : {}),
  };

  const nextTurns = prev.turns.slice();
  if (idx >= 0) nextTurns[idx] = updatedTurn;
  else {
    nextTurns.push(updatedTurn);
    nextTurns.sort((a: TurnView, b: TurnView) => a.seq - b.seq);
  }

  const nextTopic = {
    ...prev.topic,
    ...(updatedTurn.status === 'running' ? { state: '在做', tone: 'running' } : {}),
    progress: {
      ...(prev.topic.progress ?? {}),
      ...(ev.live_stage ? { live_stage: ev.live_stage } : {}),
      ...(ev.heartbeat_at !== undefined ? { heartbeat_at: ev.heartbeat_at } : {}),
      ...(ev.process_alive !== undefined ? { process_alive: ev.process_alive } : {}),
      ...(ev.retry !== undefined ? { retry: ev.retry } : {}),
      ...(ev.failover !== undefined ? { failover: ev.failover } : {}),
    },
  };

  return { next: { ...prev, topic: nextTopic, turns: nextTurns }, needResync };
}
