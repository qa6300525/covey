/* 输入框的草稿（T1081 composerStore）：以前草稿放在整个对话组件的 state 里，打一个字整段对话（几十上百轮）跟着重画一遍，
 * 同一个按键里还要把草稿 JSON 写一次 localStorage。现在草稿在这里，按话题分开订阅：只有输入框自己、问题面板（要读写的字）跟着变；
 * 写 localStorage 合并成 500 毫秒一次、放到空闲时做，页面切走、关掉时马上写。存法和键名同以前（covey.draft.<话题>，14 天过期）。 */
import { create } from 'zustand';
import { whenIdle } from './idle';

const DRAFT_PREFIX = 'covey.draft.';
const DRAFT_DAYS = 14;
/** 写 localStorage 最多多久一次 */
const DRAFT_SAVE_MS = 500;

interface Drafts {
  d: Record<string, string>;
}

const useDraftStore = create<Drafts>(() => ({ d: {} }));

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

function writeStored(key: string, v: string): void {
  try {
    if (v.trim()) window.localStorage.setItem(DRAFT_PREFIX + key, JSON.stringify({ text: v, at: Date.now() }));
    else window.localStorage.removeItem(DRAFT_PREFIX + key);
  } catch {
    /* 存不下（隐私模式、满了）就只在内存里 */
  }
}

/** 读过 localStorage 的话题（读一次） */
const loaded = new Set<string>();
/** 改了还没写进 localStorage 的话题 */
const dirty = new Set<string>();
let saveTimer = 0;
let cancelIdle: (() => void) | null = null;

function ensure(key: string): string {
  const cur: string | undefined = useDraftStore.getState().d[key];
  if (cur !== undefined || loaded.has(key)) return cur ?? '';
  loaded.add(key);
  const v: string = typeof window === 'undefined' ? '' : readStored(key);
  // 第一次读：直接放进状态，不通知（读的人自己拿到的就是它）
  useDraftStore.getState().d[key] = v;
  return v;
}

/** 把没写的草稿写进 localStorage */
export function flushDrafts(): void {
  if (saveTimer && typeof window !== 'undefined') window.clearTimeout(saveTimer);
  saveTimer = 0;
  cancelIdle?.();
  cancelIdle = null;
  const d: Record<string, string> = useDraftStore.getState().d;
  for (const k of dirty) writeStored(k, d[k] ?? '');
  dirty.clear();
}

function schedule(): void {
  if (typeof window === 'undefined' || saveTimer) return;
  saveTimer = window.setTimeout(() => {
    saveTimer = 0;
    cancelIdle = whenIdle(() => {
      cancelIdle = null;
      flushDrafts();
    }, 1000);
  }, DRAFT_SAVE_MS);
}

if (typeof window !== 'undefined') {
  window.addEventListener('pagehide', flushDrafts);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushDrafts();
  });
}

export const getDraft = (key: string): string => ensure(key);

/** 改草稿：内存马上变（输入框、问题面板跟着），localStorage 合并着写 */
export function setDraft(key: string, v: string): void {
  ensure(key);
  if (useDraftStore.getState().d[key] === v) return;
  useDraftStore.setState((s: Drafts) => ({ d: { ...s.d, [key]: v } }));
  dirty.add(key);
  // 清空（发出去了）马上删，别让刷新后旧草稿又回来
  if (!v.trim()) {
    writeStored(key, v);
    dirty.delete(key);
    return;
  }
  schedule();
}

/** 这个话题的草稿（只有它变了才重画） */
export function useDraft(key: string): string {
  ensure(key);
  return useDraftStore((s: Drafts) => s.d[key] ?? '');
}
