import { useSyncExternalStore } from 'react';
import type { OutboxRequest } from '@shared/api.interface';

/** 每个对话在页面里的小状态：草稿、刚发出还没回来的话。切换对话不丢；草稿另存进 localStorage。 */

/** 草稿（T616）：内存里一份，另存进 localStorage，切换对话、刷新页面、关了再开都在；发出去或清空就删 */
const DRAFT_PREFIX = 'covey.draft.';
const DRAFT_DAYS = 14;
const drafts = new Map<string, string>();
function readStored(key: string): string {
  try {
    const raw: string | null = window.localStorage.getItem(DRAFT_PREFIX + key);
    if (!raw) return '';
    const v = JSON.parse(raw) as { text?: unknown; at?: unknown };
    if (typeof v.text !== 'string' || typeof v.at !== 'number' || Date.now() - v.at > DRAFT_DAYS * 86400000) return '';
    return v.text;
  } catch {
    return '';
  }
}
export const getDraft = (key: string): string => {
  if (!drafts.has(key)) drafts.set(key, readStored(key));
  return drafts.get(key) ?? '';
};
export const setDraft = (key: string, v: string): void => {
  drafts.set(key, v);
  try {
    if (v.trim()) window.localStorage.setItem(DRAFT_PREFIX + key, JSON.stringify({ text: v, at: Date.now() }));
    else window.localStorage.removeItem(DRAFT_PREFIX + key);
  } catch {
    /* 存不下（隐私模式、满了）就只在内存里 */
  }
};
export function flushDrafts(): void {
  drafts.forEach((v: string, k: string) => setDraft(k, v));
}

/** 每个会话按版本（updated_at）去重发送 seen：同一轮不重复发，有新一轮完成时再次放行 */
const seenSent = new Map<string, number>();
export const markSeenSent = (key: string, version = 0): boolean => {
  const prev: number | undefined = seenSent.get(key);
  if (prev !== undefined && prev >= version) return false;
  seenSent.set(key, version);
  return true;
};
export const resetSeenSent = (): void => {
  seenSent.clear();
};

export interface Pending {
  id: string;
  text: string;
  at: number;
  /** 发出时这个话题已有的最大 seq；之后出现同文的 owner 轮就算回来了 */
  baseSeq: number;
  phase: 'sending' | 'sent' | 'failed';
  error?: string;
  /** v20：带的附件（气泡里列名字）；图片另带本地地址和尺寸（T933：发出就看得到图，不等 Covey 传上来） */
  files?: PendingFile[];
  /** 发出去的原样（种类、交给谁、payload）：没发出去或没办成时照它重发。只在内存里，刷新页面就没了 */
  retry?: Omit<OutboxRequest, 'op_id'>;
  /** 输入框里的原文（带 @ 胶囊的记号）：放回输入框用；没有就用 text */
  draft?: string;
}

export interface PendingFile {
  name: string;
  mime: string;
  src?: string;
  w?: number;
  h?: number;
}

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
const localListeners = new Set<() => void>();
export const localImagesOf = (files: PendingFile[] | undefined): LocalImage[] =>
  (files ?? []).filter((f: PendingFile) => !!f.src).map((f: PendingFile) => ({ id: '', kind: 'sent' as const, src: f.src as string, w: f.w, h: f.h }));
export function keepLocalImages(turnKey: string, imgs: LocalImage[]): void {
  if (!imgs.length || locals.get(turnKey) === imgs) return;
  locals.set(turnKey, imgs);
  if (locals.size > 60) locals.delete(locals.keys().next().value as string);
  localListeners.forEach((l: () => void) => l());
}
export function useLocalImages(turnKey: string): LocalImage[] {
  return useSyncExternalStore(
    (cb: () => void) => {
      localListeners.add(cb);
      return () => localListeners.delete(cb);
    },
    () => locals.get(turnKey) ?? NO_LOCAL,
  );
}

const EMPTY: Pending[] = [];
const PENDING_STORAGE_PREFIX = 'covey.pending.v1.';
const PENDING_STORAGE_TTL_MS = 5 * 60 * 1000;
const pending = new Map<string, Pending[]>();
const hydratedPending = new Set<string>();
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());

function readPendingStorage(key: string): Pending[] {
  if (typeof window === 'undefined') return EMPTY;
  try {
    const raw: string | null = window.sessionStorage.getItem(PENDING_STORAGE_PREFIX + key);
    if (!raw) return EMPTY;
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return EMPTY;
    const now: number = Date.now();
    const list: Pending[] = parsed.filter((x: unknown): x is Pending => {
      if (!x || typeof x !== 'object') return false;
      const p = x as Partial<Pending>;
      return (
        typeof p.id === 'string' &&
        !!p.id &&
        typeof p.text === 'string' &&
        typeof p.at === 'number' &&
        now - p.at <= PENDING_STORAGE_TTL_MS &&
        typeof p.baseSeq === 'number' &&
        (p.phase === 'sending' || p.phase === 'sent' || p.phase === 'failed')
      );
    }).map((p: Pending) => ({
      ...p,
      // 刷新后原 POST 连接已断，处于 sending 的项视为已发出/待对账态避免永卡“发送中”
      phase: p.phase === 'sending' ? 'sent' : p.phase,
    }));
    if (list.length !== parsed.length) writePendingStorage(key, list);
    return list.length ? list : EMPTY;
  } catch {
    return EMPTY;
  }
}

function writePendingStorage(key: string, list: Pending[]): void {
  if (typeof window === 'undefined') return;
  try {
    if (!list.length) {
      window.sessionStorage.removeItem(PENDING_STORAGE_PREFIX + key);
      return;
    }
    const slim: Pending[] = list.map((p: Pending) => ({
      id: p.id,
      text: p.text,
      at: p.at,
      baseSeq: p.baseSeq,
      phase: p.phase,
      ...(p.error ? { error: p.error } : {}),
      ...(p.draft ? { draft: p.draft } : {}),
      ...(p.retry ? { retry: p.retry } : {}),
      ...(p.files?.length ? { files: p.files.map((f: PendingFile) => ({ name: f.name, mime: f.mime })) } : {}),
    }));
    window.sessionStorage.setItem(PENDING_STORAGE_PREFIX + key, JSON.stringify(slim));
  } catch {
    /* 隐私模式或空间满时退回纯内存 */
  }
}

function ensurePendingHydrated(key: string): Pending[] {
  if (!hydratedPending.has(key)) {
    hydratedPending.add(key);
    const stored: Pending[] = readPendingStorage(key);
    if (stored.length) pending.set(key, stored);
  }
  return pending.get(key) ?? EMPTY;
}

export function getPending(key: string): Pending[] {
  return ensurePendingHydrated(key);
}

export function addPending(key: string, p: Pending): void {
  const next: Pending[] = [...ensurePendingHydrated(key), p];
  pending.set(key, next);
  writePendingStorage(key, next);
  emit();
}
export function patchPending(key: string, id: string, patch: Partial<Pending>): void {
  const cur: Pending[] = ensurePendingHydrated(key);
  const next: Pending[] = cur.map((p: Pending) => (p.id === id ? { ...p, ...patch } : p));
  pending.set(key, next);
  writePendingStorage(key, next);
  emit();
}
export function removePending(key: string, ids: string[]): void {
  const cur: Pending[] = ensurePendingHydrated(key);
  const next: Pending[] = cur.filter((p: Pending) => !ids.includes(p.id));
  if (next.length === cur.length) return;
  pending.set(key, next);
  writePendingStorage(key, next);
  emit();
}

export function usePending(key: string): Pending[] {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => ensurePendingHydrated(key),
  );
}
