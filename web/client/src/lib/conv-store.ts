import { useSyncExternalStore } from 'react';
import { createSubscribers } from '@client/src/lib/subscribers';
import { pendingOps, type Pending, type PendingFile, type PendingOp, type PendingOpPhase } from '@client/src/data/pendingOps';

export type { Pending, PendingFile };

/** 每个对话在页面里的小状态：滚动位置、草稿、刚发出还没回来的话。切换对话、重载与保活切回都不丢；草稿与滚动位置另存进 localStorage。 */

export interface ScrollState {
  top: number;
  bottom: boolean;
  /** 离开时向上展开过的末屏窗口大小（仅历史位置持久化，刷新后恢复同窗口与同位置） */
  win?: number;
  /** 最近写入时间戳（ms），用于本地 LRU 淘汰 */
  at?: number;
}
const SCROLL_KEY = 'covey.scroll.v1';
const SCROLL_MAX = 120;
const SCROLL_WIN_MAX = 200;
const scrolls = new Map<string, ScrollState>();
const feedWins = new Map<string, number>();
let scrollLoaded = false;
let scrollSaveTimer = 0;

function ensureScrollLoaded(): void {
  if (scrollLoaded) return;
  scrollLoaded = true;
  if (typeof window === 'undefined' || !window.localStorage) return;
  try {
    const raw: string | null = window.localStorage.getItem(SCROLL_KEY);
    if (!raw) return;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return;
    const entries: [string, ScrollState][] = [];
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (!v || typeof v !== 'object') continue;
      const rec = v as { top?: unknown; bottom?: unknown; win?: unknown; at?: unknown };
      if (typeof rec.top !== 'number' || !Number.isFinite(rec.top) || typeof rec.bottom !== 'boolean') continue;
      const win: number | undefined = typeof rec.win === 'number' && Number.isFinite(rec.win) && rec.win > 8
        ? Math.min(Math.round(rec.win), SCROLL_WIN_MAX)
        : undefined;
      entries.push([k, {
        top: Math.max(0, rec.top),
        bottom: rec.bottom,
        ...(win !== undefined ? { win } : {}),
        at: typeof rec.at === 'number' ? rec.at : 0,
      }]);
    }
    entries.sort((a, b) => (a[1].at ?? 0) - (b[1].at ?? 0));
    for (const [k, s] of entries.slice(-SCROLL_MAX)) scrolls.set(k, s);
  } catch {
    // 忽略损坏的本地缓存
  }
}

export function flushScroll(): void {
  if (typeof window === 'undefined' || !window.localStorage) return;
  if (scrollSaveTimer) {
    window.clearTimeout(scrollSaveTimer);
    scrollSaveTimer = 0;
  }
  try {
    const out: Record<string, ScrollState> = {};
    for (const [k, s] of scrolls.entries()) out[k] = s;
    window.localStorage.setItem(SCROLL_KEY, JSON.stringify(out));
  } catch {
    // 存储配额满或隐私模式时静默退回内存态
  }
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('pagehide', flushScroll);
}

export const getFeedWin = (key: string): number | undefined => {
  const mem: number | undefined = feedWins.get(key);
  if (mem !== undefined) return mem;
  const s: ScrollState | undefined = getScroll(key);
  return s && !s.bottom && s.win ? s.win : undefined;
};
export const setFeedWin = (key: string, n: number): void => {
  feedWins.set(key, Math.min(Math.max(1, Math.round(n)), SCROLL_WIN_MAX));
};

export const getScroll = (key: string): ScrollState | undefined => {
  ensureScrollLoaded();
  return scrolls.get(key);
};
export const setScroll = (key: string, s: ScrollState, immediate = false): void => {
  ensureScrollLoaded();
  scrolls.delete(key);
  const winRaw: number | undefined = !s.bottom ? (s.win ?? feedWins.get(key)) : undefined;
  const win: number | undefined = winRaw && winRaw > 8 ? Math.min(Math.round(winRaw), SCROLL_WIN_MAX) : undefined;
  scrolls.set(key, {
    top: Math.max(0, Math.round(s.top)),
    bottom: s.bottom,
    ...(win !== undefined ? { win } : {}),
    at: Date.now(),
  });
  while (scrolls.size > SCROLL_MAX) {
    const oldest: string | undefined = scrolls.keys().next().value;
    if (!oldest) break;
    scrolls.delete(oldest);
  }
  if (immediate) {
    flushScroll();
    return;
  }
  if (typeof window !== 'undefined' && !scrollSaveTimer) {
    scrollSaveTimer = window.setTimeout(flushScroll, 180);
  }
};

/** 草稿（T616）：内存里一份，另存进 localStorage，切换对话、刷新页面、关了再开都在；发出去或清空就删。
 *  T1081：放进 composerStore（按话题订阅、合并着写盘），这里转一下，老的调用照旧 */
export { getDraft, setDraft, useDraft, flushDrafts } from './composerStore';

/** 每个话题的每一版结果只发一次 seen；换了新一轮结果后允许再次发送，发失败时清理重试 */
const seenSent = new Map<string, string>();
export const markSeenSent = (key: string, token = ''): boolean => {
  if (seenSent.get(key) === token) return false;
  seenSent.set(key, token);
  return true;
};
export const clearSeenSent = (key: string, token?: string): void => {
  if (token === undefined || seenSent.get(key) === token) seenSent.delete(key);
};

/** 你那一行回来了、Covey 的图还没到时先画的本地图：轮次 key -> 图；Covey 的图一到那一行就用它的（chatTurn） */
export interface LocalImage {
  id: string;
  kind: 'sent';
  src: string;
  w?: number;
  h?: number;
}
const NO_LOCAL: LocalImage[] = [];
const locals = new Map<string, LocalImage[]>();
const localListeners = createSubscribers();
export const localImagesOf = (files: PendingFile[] | undefined): LocalImage[] =>
  (files ?? [])
    .filter((f: PendingFile) => !!f.src)
    .map((f: PendingFile) => ({
      id: (f.id ?? '').trim(),
      kind: 'sent' as const,
      src: f.src as string,
      w: f.w,
      h: f.h,
    }));

/** 当服务端已回显该轮的 sent 图片列表且数量一致时，将本地临时图绑定到服务端内容哈希 id，确保多图撤回时按 id 精确对应缩略图 */
export function bindLocalImagesToTurn(
  localImgs: readonly LocalImage[],
  turnImages?: readonly { id: string; kind?: string }[],
): LocalImage[] {
  if (!localImgs.length || !turnImages?.length) return [...localImgs];
  const sentTurnImgs = turnImages.filter((im) => (im.kind ?? 'sent') === 'sent');
  if (sentTurnImgs.length !== localImgs.length) return [...localImgs];
  return localImgs.map((img: LocalImage, i: number): LocalImage => {
    const serverId: string = (sentTurnImgs[i]?.id ?? '').trim().toLowerCase();
    return serverId ? { ...img, id: serverId } : img;
  });
}
export function keepLocalImages(turnKey: string, imgs: LocalImage[]): void {
  if (!imgs.length || locals.get(turnKey) === imgs) return;
  locals.set(turnKey, imgs);
  if (locals.size > 60) locals.delete(locals.keys().next().value as string);
  localListeners.emit();
}
export function useLocalImages(turnKey: string): LocalImage[] {
  return useSyncExternalStore(
    (cb: () => void) => localListeners.subscribe(cb),
    () => locals.get(turnKey) ?? NO_LOCAL,
  );
}
export const getLocalImages = (turnKey: string): LocalImage[] => locals.get(turnKey) ?? NO_LOCAL;

/** 提前到达的发送态补丁（当 POST 响应早于 afterSend 时暂存，避免 addPending 把 sent/failed 覆盖回 sending） */
const earlySayPhase = new Map<string, { phase: PendingOpPhase; error?: string }>();

/** 写入一条待确认发件（直接落进统一的 pendingOps 薄层并按作用域持久化到 IndexedDB） */
export function addPending(key: string, p: Pending, targetTopicKey?: string, room?: boolean, targetJobId?: string): void {
  const existing: PendingOp | undefined = pendingOps.get(p.id);
  const early = earlySayPhase.get(p.id);
  earlySayPhase.delete(p.id);
  const basePhase: PendingOpPhase = p.phase === 'failed' ? 'unsent' : p.phase === 'sent' ? 'waiting' : 'sending';
  const phase: PendingOpPhase = existing && existing.phase !== 'sending'
    ? existing.phase
    : early
      ? early.phase
      : basePhase;
  const error: string | undefined = existing?.error ?? early?.error ?? p.error;
  const resolvedTarget: string = p.targetTopicKey || targetTopicKey || existing?.topicKey || key;
  const resolvedRoom: boolean = p.room !== undefined ? p.room : Boolean(room);
  pendingOps.upsert({
    opId: p.id,
    kind: 'say',
    outboxKind: 'say',
    topicKey: resolvedTarget,
    viewKey: key,
    phase,
    message: existing?.message ?? '',
    ...(error ? { error } : {}),
    createdAt: p.at,
    updatedAt: Date.now(),
    ...(existing?.doneAt ? { doneAt: existing.doneAt } : {}),
    settled: existing?.settled ?? false,
    intent: {
      type: 'say',
      text: p.text,
      baseSeq: p.baseSeq,
      ...(p.delivery ? { delivery: p.delivery } : {}),
      ...(targetJobId ? { targetJobId } : existing?.intent.type === 'say' && existing.intent.targetJobId ? { targetJobId: existing.intent.targetJobId } : {}),
      ...(resolvedRoom ? { room: true } : {}),
      ...(p.targetRoom ? { targetRoom: p.targetRoom } : {}),
      ...(p.fromActivity ? { fromActivity: true } : {}),
      targetTopicKey: resolvedTarget,
      ...(p.to?.length ? { to: [...p.to] } : {}),
      ...(p.integrator ? { integrator: p.integrator } : {}),
      ...(p.quote ? { quote: { ...p.quote } } : {}),
      ...(p.rawText ? { rawText: p.rawText } : {}),
      ...(p.files?.length ? { files: p.files } : {}),
      ...(p.reuseImages?.length ? { reuseImages: p.reuseImages } : {}),
    },
  });
}

/** 未送达（unsent）发件沿用原 op_id 重试前，重新登记本轮发送并清空旧报错 */
export function prepareRetryPending(id: string): void {
  earlySayPhase.delete(id);
  const cur: PendingOp | undefined = pendingOps.get(id);
  if (cur && cur.phase === 'unsent') {
    pendingOps.upsert({
      ...cur,
      phase: 'sending',
      message: '',
      error: undefined,
      settled: false,
      updatedAt: Date.now(),
    });
  }
}

export function patchPending(_key: string, id: string, patch: Partial<Pending>): void {
  const nextPhase: PendingOpPhase | undefined = patch.phase === 'failed'
    ? 'unsent'
    : patch.phase === 'sent'
      ? 'waiting'
      : patch.phase === 'sending'
        ? 'sending'
        : undefined;
  const cur: PendingOp | undefined = pendingOps.get(id);
  if (!cur) {
    if (nextPhase) earlySayPhase.set(id, { phase: nextPhase, ...(patch.error ? { error: patch.error } : {}) });
    return;
  }
  // 阶段照 opCore.nextPhase 改：POST 报错时 Covey 那边已经办好、拒收的不改回“没发出去”，已经过了发送中的不退回 waiting
  if (nextPhase === 'unsent') pendingOps.apply(id, 'lost', { message: patch.error });
  else if (nextPhase === 'waiting') pendingOps.apply(id, 'posted');
  if (patch.awaitingConfirm) pendingOps.apply(id, 'timeout');
  if (patch.error !== undefined && !nextPhase) pendingOps.patch(id, { error: patch.error });
}

/** 收掉几条刚发的话。被 Covey 拒收的发言不真删：留一个删掉的记号（不再画），它在历史里的残留行也跟着一直藏着，刷新后也不冒出来；
 *  答题气泡照旧直接删（问题卡按回执自己写状态，留着记号会让题卡一直说没办成） */
export function removePending(_key: string, ids: string[]): void {
  const gone: string[] = [];
  for (const id of ids) {
    earlySayPhase.delete(id);
    const op: PendingOp | undefined = pendingOps.get(id);
    if (op && op.phase === 'failed' && op.kind === 'say') {
      if (!op.dismissed) pendingOps.patch(id, { dismissed: true });
    } else {
      gone.push(id);
    }
  }
  if (gone.length) pendingOps.removeMany(gone);
}

/** 删掉一条失败的发言：本页记着的照 removePending；只在历史残留行和发件箱里认出来的（别的设备发的、或回显比回执先到），补记一个删掉的记号 */
export function dismissFailedSay(viewKey: string, p: Pending): void {
  if (pendingOps.get(p.id)) {
    removePending(viewKey, [p.id]);
    return;
  }
  const nowMs: number = Date.now();
  pendingOps.upsert({
    opId: p.id,
    kind: 'say',
    outboxKind: 'say',
    topicKey: p.targetTopicKey || viewKey,
    viewKey,
    phase: 'failed',
    message: p.error ?? '',
    ...(p.error ? { error: p.error } : {}),
    createdAt: nowMs,
    updatedAt: nowMs,
    settled: true,
    dismissed: true,
    intent: { type: 'say', text: p.text, baseSeq: p.baseSeq },
  });
}

export const getPending = (key: string): Pending[] => pendingOps.pendingSayOf(key) as Pending[];

/** 所有失败的发言与答题气泡（含删掉的记号）：内容不变时引用不变，只在失败增减或删掉时让对话重画 */
export function useFailedSays(): readonly Pending[] {
  return useSyncExternalStore(
    (cb: () => void) => pendingOps.subscribeAll(cb),
    () => pendingOps.failedSays(),
  );
}

export function usePending(key: string): Pending[] {
  return useSyncExternalStore(
    (cb: () => void) => pendingOps.subscribePendingSay(key, cb),
    () => pendingOps.pendingSayOf(key) as Pending[],
  );
}
