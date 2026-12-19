import { mergeLiveUsage } from '@shared/usage';
import { normalizeJobId } from '@shared/liveStage';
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

function maxEventTs(list: readonly LiveProcessEvent[]): number {
  let best = 0;
  for (const e of list) {
    if (typeof e.ts === 'number' && e.ts > best) best = e.ts;
  }
  return best;
}

export function mergeEvents(prev: readonly LiveProcessEvent[] | undefined, incoming: readonly LiveProcessEvent[] | undefined): LiveProcessEvent[] | undefined {
  if (!incoming?.length) return prev ? [...prev] : undefined;
  // Bridge 重编 seq=1 发送滑窗时，拒绝时间更老的滞后旧窗回退覆写
  if (incoming[0].seq === 1) {
    if (prev && prev.length > 0) {
      const prevMax = maxEventTs(prev);
      const incMax = maxEventTs(incoming);
      if (incMax > 0 && prevMax > 0 && incMax < prevMax - 0.5 && incoming.length <= prev.length) {
        return [...prev];
      }
      if (!(prev.length > incoming.length && prev[0].ts === incoming[0].ts)) {
        return [...incoming];
      }
    } else {
      return [...incoming];
    }
  }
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
  let appended = false;
  for (let i = 0; i < incoming.length; i += 1) {
    const s = incoming[i];
    const k = stepKey(s, out.length + i);
    const hit = idx.get(k);
    if (hit !== undefined) out[hit] = { ...out[hit], ...s };
    else {
      idx.set(k, out.length);
      out.push(s);
      appended = true;
    }
  }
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
    if (outOfOrder) out.sort((a, b) => (a.started_at ?? 0) - (b.started_at ?? 0));
  }
  return out.length > 80 ? out.slice(-80) : out;
}

const isTerminalStatus = (st: string | undefined): boolean => st === 'done' || st === 'failed' || st === 'stopped';

export function applyLiveEventToTurns(
  prev: TurnsResponse | undefined,
  ev: TurnLiveSseEvent,
): { next: TurnsResponse | undefined; needResync: boolean } {
  if (!prev || prev.topic.key !== ev.topic_key) return { next: prev, needResync: false };

  let needResync = Boolean(ev.resync);
  let idx = prev.turns.findIndex((t: TurnView) => t.seq === ev.turn_seq && t.role !== 'owner');
  let existing: TurnView | undefined = idx >= 0 ? prev.turns[idx] : undefined;

  if (!existing && ev.job_id) {
    const byJobIdx = prev.turns.findIndex((t: TurnView) => t.role === 'agent' && t.job_id === ev.job_id);
    if (byJobIdx >= 0) {
      const byJob = prev.turns[byJobIdx];
      // 同 job 已终态或 turn_seq 跳变巨大（旧版 Bridge 把 job_id 误当 turn_seq）：拒绝追加幽灵轮
      const smallShift = ev.turn_seq !== byJob.seq && Math.abs(ev.turn_seq - byJob.seq) <= 8;
      if (isTerminalStatus(byJob.status) || !smallShift) {
        return { next: prev, needResync: false };
      }
      // 运行中因 steer/排队补充上移或收件滑窗下移（±8 内）：若目标 seq 尚被 owner 占用则暂保原 seq 防碰撞并立刻触发 resync，否则原地迁移
      const seqOccupied = prev.turns.some((t: TurnView, i: number) => i !== byJobIdx && t.seq === ev.turn_seq);
      idx = byJobIdx;
      existing = seqOccupied
        ? byJob
        : { ...byJob, key: ev.turn_key || `${ev.topic_key}:${ev.turn_seq}`, seq: ev.turn_seq };
      needResync = true;
    }
  }
  if (existing && (isTerminalStatus(existing.status)
    || (existing.job_id && ev.job_id && existing.job_id !== ev.job_id))) {
    return { next: prev, needResync: false };
  }
  if (existing && typeof existing.live_seq === 'number' && ev.live_seq < existing.live_seq) {
    return { next: prev, needResync: false };
  }

  const nextStatus = ev.status || existing?.status || 'running';
  let nextBody = existing?.body ?? '';
  if (typeof ev.full_text === 'string') {
    // 护栏：运行中收到 full_text: ""（如调工具清空 live-text.txt）不擦除已有非空正文，防止闪空骤缩
    if (ev.full_text !== '' || isTerminalStatus(nextStatus) || nextBody.length === 0) {
      nextBody = ev.full_text;
    }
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
  const nextUsage = mergeLiveUsage(existing?.usage, m);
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
  if (idx >= 0) {
    nextTurns[idx] = updatedTurn;
    nextTurns.sort((a: TurnView, b: TurnView) => a.seq - b.seq);
  } else {
    nextTurns.push(updatedTurn);
    nextTurns.sort((a: TurnView, b: TurnView) => a.seq - b.seq);
  }

  const evJobRaw: string = typeof ev.job_id === 'string' ? ev.job_id.trim() : '';
  const evJobNum: string = normalizeJobId(ev.job_id);
  const prevProg = prev.topic.progress;
  const prevProgJob: string = normalizeJobId(prevProg?.job_id);
  let prevAgentJobRaw = '';
  for (let i = prev.turns.length - 1; i >= 0; i -= 1) {
    const t = prev.turns[i];
    if (t.role === 'owner' || t.role === 'event') continue;
    const jid = typeof t.job_id === 'string' ? t.job_id.trim() : '';
    if (jid) {
      prevAgentJobRaw = jid;
      break;
    }
  }
  const staleOlderEvent: boolean = Boolean(evJobNum && prevProgJob && Number(evJobNum) < Number(prevProgJob));
  const switchedJob: boolean = Boolean(
    evJobRaw
    && !staleOlderEvent
    && (
      (evJobNum && prevProgJob && prevProgJob !== evJobNum)
      || (!prevProgJob && !existing && prevAgentJobRaw && prevAgentJobRaw !== evJobRaw)
      || (!prevProgJob && !existing && prevProg?.stopping === true)
    ),
  );
  const baseProgress = switchedJob ? {} : (prevProg ?? {});
  const nextProgress = staleOlderEvent
    ? prevProg
    : {
        ...baseProgress,
        ...(evJobNum ? { job_id: Number(evJobNum) } : {}),
        ...(switchedJob && updatedTurn.stopping ? { stopping: true } : {}),
        ...(ev.live_stage ? { live_stage: ev.live_stage } : {}),
        ...(ev.heartbeat_at !== undefined ? { heartbeat_at: ev.heartbeat_at } : {}),
        ...(ev.process_alive !== undefined ? { process_alive: ev.process_alive } : {}),
        ...(ev.retry !== undefined ? { retry: ev.retry } : {}),
        ...(ev.failover !== undefined ? { failover: ev.failover } : {}),
      };

  const nextTopic = {
    ...prev.topic,
    ...(updatedTurn.status === 'running' ? { state: '在做', tone: 'running' } : {}),
    ...(nextProgress !== undefined ? { progress: nextProgress } : {}),
  };

  return { next: { ...prev, topic: nextTopic, turns: nextTurns }, needResync };
}
