import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { OutboxRequest, OutboxResponse, OutboxStatus, RoomResponse, SnapshotResponse, TurnsResponse } from '@shared/api.interface';
import { fetchOutboxStatus, getSnapshotEtag, postOutbox } from '@client/src/api/workbench';
import { ROOM_KEY, SETTINGS_KEY, SNAPSHOT_KEY, TIDY_KEY, turnsKey } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { snapshotOptimisticGuard } from './optimisticGuard';
import { OP_WAIT_MS, opDelay, opWords, type OpPhase } from './opWords';
import {
  applyOptimistic, expectation, isMemoryPullKey, patchedPulls, pullId, pullPlan, QUIET_MS, QUIET_WAIT_S, quietGap, settle, settleMs, shouldUndo, trackReceipt, undoOptimistic,
  type Optimistic, type Pull, type TrackDeps, type TrackResult, type View,
} from './opTrack';

/* 发件箱的操作统一从这里发、在这里等回执和拉数据（T647 P1-C2，T765 F1）：说法在 opWords.ts，等法和拉数据的节奏在 opTrack.ts。 */

const sleep = (ms: number): Promise<void> => new Promise<void>((r: () => void) => window.setTimeout(r, ms));

/** 发一条操作的结果：done、failed 带 Covey 的回执；unsent 是请求没发出去；timeout 是等满了还没回音（操作还在发件箱里） */
export interface OpResult {
  phase: Extract<OpPhase, 'done' | 'failed' | 'unsent' | 'timeout'>;
  message: string;
  settled?: Promise<boolean>;
}

/** 长轮询一次最多挂多久（服务端 /api/outbox/:opId 的 wait_ms 上限是 10 秒） */
export const LONG_WAIT_MS = 8000;

/** 等 opId 的回执：用长轮询挂着等，回执到了立刻返回 */
export async function waitOutbox(
  opId: string,
  { ms = OP_WAIT_MS, gone = () => false, signal, peer }: { ms?: number; gone?: () => boolean; signal?: AbortSignal; peer?: string } = {},
): Promise<OutboxStatus | null> {
  const deadline: number = Date.now() + ms;
  let slow = 0;
  while (Date.now() < deadline) {
    if (gone() || signal?.aborted) return null;
    const t0: number = Date.now();
    try {
      const r: OutboxStatus = await fetchOutboxStatus(opId, { waitMs: Math.min(LONG_WAIT_MS, Math.max(1, deadline - t0)), signal, peer });
      if (r.state === 'done' || r.state === 'failed') return r;
      if (Date.now() - t0 >= 300) continue;
    } catch {
      if (signal?.aborted) return null;
    }
    await sleep(opDelay(slow));
    slow += 1;
  }
  return null;
}

/** 等 opId 的回执：问到 done/failed 就返回；等满 ms（默认 OP_WAIT_MS）是 timeout */
export async function waitOp(opId: string, gone: () => boolean = () => false, ms: number = OP_WAIT_MS, peer?: string): Promise<OpResult> {
  const r: OutboxStatus | null = await waitOutbox(opId, { ms, gone, peer });
  return r && (r.state === 'done' || r.state === 'failed') ? { phase: r.state, message: r.message || '' } : { phase: 'timeout', message: '' };
}

/* ---------- 跟踪器的小仓库：谁发的、等到哪一步，按 op_id 读 ---------- */

export interface Tracked {
  opId: string;
  phase: 'waiting' | 'done' | 'failed' | 'timeout';
  message: string;
  settled: boolean;
  at: number;
}
const tracked = new Map<string, Tracked>();
const listeners = new Set<() => void>();
const KEEP_TRACKED = 80;
function setTracked(t: Tracked): void {
  tracked.delete(t.opId);
  tracked.set(t.opId, t);
  while (tracked.size > KEEP_TRACKED) tracked.delete(tracked.keys().next().value as string);
  listeners.forEach((l: () => void) => l());
}
const patchTracked = (opId: string, patch: Partial<Tracked>): void => {
  const cur: Tracked | undefined = tracked.get(opId);
  if (cur) setTracked({ ...cur, ...patch });
};

export const trackedOf = (opId: string): Tracked | undefined => tracked.get(opId);

export function useTrackedOp(opId: string | undefined): Tracked | undefined {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => (opId ? tracked.get(opId) : undefined),
  );
}

const no = { cancelRefetch: false } as const;

const USAGE_KEY = ['usage'] as const;
const MEMORY_KEY = ['memory'] as const;
const UPGRADE_KEY = ['upgrade'] as const;
const SCHEDULES_KEY = ['schedules'] as const;

async function pullOf(qc: QueryClient, p: Pull): Promise<void> {
  const key: readonly unknown[] =
    p.t === 'snapshot' ? SNAPSHOT_KEY
    : p.t === 'turns' ? turnsKey(p.key)
    : p.t === 'room' ? ROOM_KEY
    : p.t === 'settings' ? SETTINGS_KEY
    : p.t === 'tidy' ? TIDY_KEY
    : p.t === 'upgrade' ? UPGRADE_KEY
    : p.t === 'quota' ? USAGE_KEY
    : p.t === 'schedules' ? SCHEDULES_KEY
    : MEMORY_KEY;
  const filters =
    p.t === 'memory'
      ? ({ queryKey: key, type: 'active', predicate: (q: { queryKey: readonly unknown[] }): boolean => isMemoryPullKey(q.queryKey) } as const)
      : ({ queryKey: key, type: 'active' } as const);
  // 按前缀认（大厅连同专项页的那几份，T1144）：find 只认完全相同的键
  const inflight: boolean = qc.getQueryCache().findAll(filters).some((q) => q.state.fetchStatus === 'fetching');
  await qc.refetchQueries(filters, no);
  if (inflight) await qc.refetchQueries(filters, no);
}

function depsFor(qc: QueryClient, body: Pick<OutboxRequest, 'topic_key'>, peer?: string): { deps: TrackDeps; before: Set<string> } {
  const turns = (): TurnsResponse | undefined => (body.topic_key ? qc.getQueryData<TurnsResponse>(turnsKey(body.topic_key)) : undefined);
  // 预期的新状态只看有页面在用的轮次（T1130）：话题页没开着时缓存里那份不会再取，停止的预期照它看就永远是“还在做”，改看快照
  const liveTurns = (): TurnsResponse | undefined =>
    body.topic_key && qc.getQueryCache().find({ queryKey: turnsKey(body.topic_key), type: 'active' }) ? turns() : undefined;
  // 大厅和专项页负责人对话的几份（T1144：专项的那份单独缓存，键以 ROOM_KEY 开头）合起来看
  const room = (): RoomResponse | undefined => {
    const all: RoomResponse[] = qc.getQueriesData<RoomResponse>({ queryKey: ROOM_KEY })
      .map(([, d]) => d).filter((d: RoomResponse | undefined): d is RoomResponse => !!d);
    return all.length > 1 ? { ...all[0], turns: all.flatMap((d: RoomResponse) => d.turns) } : all[0];
  };
  const before = new Set<string>([...(turns()?.turns ?? []), ...(room()?.turns ?? [])].map((t: { key: string }) => t.key));
  return {
    before,
    deps: {
      now: Date.now,
      sleep,
      status: (opId: string, waitSec: number) => fetchOutboxStatus(opId, { waitMs: waitSec > 0 ? waitSec * 1000 : 0, peer }),
      pull: (p: Pull) => pullOf(qc, p),
      view: (): View => ({ turns: liveTurns(), room: room(), snap: qc.getQueryData(SNAPSHOT_KEY) }),
    },
  };
}

/** 短操作直接走 POST /api/outbox?wait_ms=2000，将 3 跳 RTT 压成 1 跳（超 2s 退回长轮询 GET） */
export const SHORT_OP_WAIT_MS = 2000;
const SHORT_OP_KINDS: ReadonlySet<string> = new Set([
  'say',
  'answer',
  'stop',
  'switch',
  'dismiss',
  'end',
  'recover',
  'reopen',
  'queue_edit',
  'queue_remove',
  'queue_steer',
  'topic_pin',
  'topic_archive',
  'project_pin',
  'stop_and_retry',
  'stop_and_switch',
  'council_say',
  'council_decide',
  'terminal_ticket',
]);
export const shortOpWaitMs = (kind: string): number => (SHORT_OP_KINDS.has(kind) ? SHORT_OP_WAIT_MS : 0);

export function putOptimistic(qc: QueryClient, body: OutboxRequest): Optimistic | null {
  const box: { mark: Optimistic | null } = { mark: null };
  qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, (prev: SnapshotResponse | undefined) => {
    const got = applyOptimistic(prev, body);
    if (!got) return prev;
    box.mark = got.mark;
    return got.snap;
  });
  if (box.mark) snapshotOptimisticGuard.register(box.mark, getSnapshotEtag());
  return box.mark;
}

export function dropOptimistic(qc: QueryClient, mark: Optimistic): void {
  snapshotOptimisticGuard.release(mark);
  qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, (prev: SnapshotResponse | undefined) => undoOptimistic(prev, mark) ?? prev);
}

function toImmediateResult(res: OutboxResponse | undefined): TrackResult | null {
  if (!res || (res.state !== 'done' && res.state !== 'failed')) return null;
  return { phase: res.state, message: res.message ?? '' };
}

export async function trackOp(
  qc: QueryClient,
  body: OutboxRequest,
  o: { gone?: () => boolean; ms?: number; quiet?: boolean; peer?: string; initialResult?: OutboxResponse; mark?: Optimistic | null } = {},
): Promise<OpResult> {
  const { deps, before } = depsFor(qc, body, o.peer);
  setTracked({ opId: body.op_id, phase: 'waiting', message: '', settled: false, at: Date.now() });
  const mark: Optimistic | null = o.mark !== undefined ? o.mark : putOptimistic(qc, body);
  const immediate: TrackResult | null = toImmediateResult(o.initialResult);
  const r: TrackResult = immediate ?? await trackReceipt(deps, body.op_id, o.quiet
    ? { ms: o.ms ?? QUIET_MS, gone: o.gone, waitSec: QUIET_WAIT_S, gap: quietGap }
    : { ms: o.ms, gone: o.gone });
  if (mark && shouldUndo(r.phase, !!o.gone?.())) dropOptimistic(qc, mark);
  if (r.phase === 'timeout') {
    if (mark) snapshotOptimisticGuard.release(mark);
    patchTracked(body.op_id, { phase: 'timeout', settled: true });
    return { phase: 'timeout', message: '' };
  }
  patchTracked(body.op_id, { phase: r.phase, message: r.message });
  const turnsActive: boolean = !body.topic_key || !!qc.getQueryCache().find({ queryKey: turnsKey(body.topic_key), type: 'active' });
  const plan = pullPlan(body, turnsActive);
  if (r.patchedItems?.length) {
    const have = new Set<string>(plan.all.map(pullId));
    for (const p of patchedPulls(r.patchedItems, body.topic_key)) if (!have.has(pullId(p))) plan.all.push(p);
  }
  const settled: Promise<boolean> = settle(deps, plan, r, expectation(body, before, r.message), settleMs(body.kind)).catch(() => false);
  void settled.then(() => {
    if (mark) snapshotOptimisticGuard.release(mark);
    patchTracked(body.op_id, { settled: true });
  });
  return { phase: r.phase, message: r.message, settled };
}

export function sendQuiet(qc: QueryClient, body: OutboxRequest): void {
  const mark: Optimistic | null = putOptimistic(qc, body);
  postOutbox(body).then(
    () => void trackOp(qc, body, { quiet: true, mark }),
    () => { if (mark) dropOptimistic(qc, mark); },
  );
}

function isQueryClient(v: unknown): v is QueryClient {
  return !!v && typeof v === 'object' && 'getQueryCache' in v;
}

/** 发一条操作并等回执；传入 QueryClient 时先 0ms 乐观更新再经 trackOp 跟踪，短操作走 POST?wait_ms=2000 压成 1 跳 RTT */
export async function sendOp(body: OutboxRequest, qc: QueryClient, onSent?: () => void, gone?: () => boolean, ms?: number, peer?: string): Promise<OpResult>;
export async function sendOp(body: OutboxRequest, onSent?: () => void, gone?: () => boolean, ms?: number, peer?: string): Promise<OpResult>;
export async function sendOp(
  body: OutboxRequest,
  qcOrOnSent?: QueryClient | (() => void),
  onSentOrGone?: (() => void) | (() => boolean),
  goneOrMs?: (() => boolean) | number,
  msOrPeer?: number | string,
  maybePeer?: string,
): Promise<OpResult> {
  if (isQueryClient(qcOrOnSent)) {
    const qc: QueryClient = qcOrOnSent;
    const onSent = onSentOrGone as (() => void) | undefined;
    const gone = goneOrMs as (() => boolean) | undefined;
    const ms = msOrPeer as number | undefined;
    const peer = maybePeer;
    const mark: Optimistic | null = putOptimistic(qc, body);
    const waitMs: number = shortOpWaitMs(body.kind);
    let posted: OutboxResponse;
    try {
      posted = await postOutbox(body, waitMs > 0 || peer ? { ...(waitMs > 0 ? { waitMs } : {}), ...(peer ? { peer } : {}) } : undefined);
    } catch (e) {
      if (mark) dropOptimistic(qc, mark);
      return { phase: 'unsent', message: errorText(e) };
    }
    onSent?.();
    return trackOp(qc, body, { gone, ms, peer, initialResult: posted, mark });
  }
  const onSent = qcOrOnSent;
  const gone = onSentOrGone as (() => boolean) | undefined;
  const ms = goneOrMs as number | undefined;
  const peer = msOrPeer as string | undefined;
  const waitMs: number = shortOpWaitMs(body.kind);
  let posted: OutboxResponse;
  try {
    posted = await postOutbox(body, waitMs > 0 || peer ? { ...(waitMs > 0 ? { waitMs } : {}), ...(peer ? { peer } : {}) } : undefined);
  } catch (e) {
    return { phase: 'unsent', message: errorText(e) };
  }
  onSent?.();
  if (posted.state === 'done' || posted.state === 'failed') {
    return { phase: posted.state, message: posted.message ?? '' };
  }
  return waitOp(body.op_id, gone, ms, peer);
}

/** 办好了：刷新这条操作碰到的话题、大厅和快照 */
export function refreshAfter(qc: QueryClient, body: Pick<OutboxRequest, 'topic_key' | 'payload'>): void {
  if (body.topic_key) void qc.invalidateQueries({ queryKey: turnsKey(body.topic_key) });
  if (body.payload?.room === true) void qc.invalidateQueries({ queryKey: ROOM_KEY });
  void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
}

export interface OutboxOp {
  phase: OpPhase | null;
  message: string;
  line: string;
  busy: boolean;
  run: (body: OutboxRequest, keep?: boolean) => Promise<OpResult>;
  reset: () => void;
}

interface Shared {
  phase: OpPhase;
  message: string;
}
const shared = new Map<string, Shared>();
const sharedListeners = new Set<() => void>();
const SHARED_KEEP_MS = 60000;
function putShared(key: string, v: Shared | null): void {
  if (v) shared.set(key, v);
  else shared.delete(key);
  sharedListeners.forEach((l: () => void) => l());
  if (v && v.phase !== 'sending' && v.phase !== 'waiting') {
    window.setTimeout(() => {
      if (shared.get(key) === v) putShared(key, null);
    }, SHARED_KEEP_MS);
  }
}
const useSharedOp = (key: string | undefined): Shared | undefined =>
  useSyncExternalStore(
    (cb: () => void) => {
      sharedListeners.add(cb);
      return () => sharedListeners.delete(cb);
    },
    () => (key ? shared.get(key) : undefined),
  );

export function useOutboxOp(shareKey?: string): OutboxOp {
  const qc: QueryClient = useQueryClient();
  const [own, setOwn] = useState<Shared | null>(null);
  const common: Shared | undefined = useSharedOp(shareKey);
  const alive = useRef<boolean>(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const put = (p: OpPhase | null, m = ''): void => {
    if (shareKey) {
      putShared(shareKey, p ? { phase: p, message: m } : null);
      return;
    }
    if (!alive.current) return;
    setOwn(p ? { phase: p, message: m } : null);
  };
  const run = async (body: OutboxRequest, keep = false): Promise<OpResult> => {
    put('sending');
    const r: OpResult = await sendOp(body, qc, () => put('waiting'), () => !keep && !shareKey && !alive.current);
    put(r.phase, r.message);
    return r;
  };
  const cur: Shared | null = shareKey ? (common ?? null) : own;
  const phase: OpPhase | null = cur?.phase ?? null;
  const message: string = cur?.message ?? '';
  return {
    phase,
    message,
    line: phase ? opWords(phase, message) : '',
    busy: phase === 'sending' || phase === 'waiting',
    run,
    reset: () => put(null),
  };
}

export function useSendAndWait(): (body: OutboxRequest, sent: string) => Promise<'done' | 'failed' | 'new'> {
  const qc: QueryClient = useQueryClient();
  return (body: OutboxRequest, sent: string) => sendAndWaitWithQc(qc, body, sent);
}

async function sendAndWaitWithQc(qc: QueryClient, body: OutboxRequest, sent: string): Promise<'done' | 'failed' | 'new'> {
  const r: OpResult = await sendOp(body, qc, () => toast.message(sent));
  const line: string = opWords(r.phase, r.message);
  if (r.phase === 'done') {
    toast.success(line);
    return 'done';
  }
  if (r.phase === 'timeout') {
    toast.message(line);
    return 'new';
  }
  toast.error(line);
  return 'failed';
}

export async function sendAndWait(body: OutboxRequest, sent: string): Promise<'done' | 'failed' | 'new'> {
  const r: OpResult = await sendOp(body, () => toast.message(sent));
  const line: string = opWords(r.phase, r.message);
  if (r.phase === 'done') {
    toast.success(line);
    return 'done';
  }
  if (r.phase === 'timeout') {
    toast.message(line);
    return 'new';
  }
  toast.error(line);
  return 'failed';
}
