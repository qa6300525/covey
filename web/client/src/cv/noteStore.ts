/**
 * 飞书直连笔记状态仓库、工作区全局宽笔记栏控制与跨窗格输入框桥接（Zustand + docCache 12 篇 LRU）：
 * - 彻底退役本地 TipTap 编辑保存通道，以飞书云文档为唯一真源（保留历史 note.md 只读预览与一键迁入）；
 * - 维护工作区级全局宽笔记栏开关、自动跟随聚焦格 / 锁定态、520/640px 宽度预设与移动端独立抽屉态；
 * - 对接后端 doc_create / doc_bind / doc_unbind / doc_fetch_view / doc_comments / doc_append_excerpt；
 * - 未绑定飞书文档时的划词摘录按站点 + 身份暂存在本机，点创建/关联后自动带入飞书文档末尾。
 */
import { useEffect, useState } from 'react';
import { create } from 'zustand';
import { del as idbDel, get as idbGet, keys as idbKeys } from 'idb-keyval';
import type { QueryClient } from '@tanstack/react-query';
import {
  NOTE_MAX_BYTES,
  type NoteDocComments,
  type NoteDocView,
  type NoteMeta,
  type NoteOpDoc,
  type NoteOpPayload,
  type NoteOpResult,
  type NoteScope,
  type OutboxRequest,
} from '@shared/api.interface';
import { bootWho, hash, siteOf } from '@client/src/data/snapCache';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import type { OpResult } from './sendOp';
import {
  clearNoteDocCache,
  getCachedNoteDoc,
  markNoteDocViewStale,
  setCachedNoteDocComments,
  setCachedNoteDocView,
  setNoteDocCacheScope,
} from './docCache';
import {
  appendToDraftMarkdown,
  normalizeFeishuTenantHost,
  noteKeyOf,
  type NoteFollowMode,
  type NoteViewMode,
  type NoteWidthPreset,
} from './noteModel';

function makeNoteOpId(): string {
  const c = typeof globalThis !== 'undefined' ? (globalThis as { crypto?: { randomUUID?: () => string } }).crypto : undefined;
  if (c?.randomUUID) return `note-${c.randomUUID()}`;
  return `note-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

const WIDTH_PRESET_KEY = 'covey.note.widthPreset.v2';
const STASH_KEY_PREFIX = 'covey.note.stash.v2:';
const LEGACY_DRAFT_KEY_PREFIX = 'covey.note.v2:';
const TENANT_HOST_KEY_PREFIX = 'covey.note.tenantHost.v2:';
const NOTE_OP_WAIT_MS = 25_000;
/** 服务端飞书文档单次操作超时上限 90s，前端放宽到 100s，避免服务端仍在落盘时误报超时 */
export const FEISHU_OP_WAIT_MS = 100_000;

export interface NoteTargetRef {
  scope: NoteScope;
  key: string;
  topicKey?: string;
  projectKey?: string;
  /** 文档签锁定作用域时透传，避免跟随全局 scopeByTopic 误切 */
  fixedScope?: NoteScope;
}

export type StashedExcerptStatus = 'pending' | 'failed' | 'uncertain';

export interface StashedFeishuExcerpt {
  id: string;
  excerpt: string;
  sourceTopicKey?: string;
  sourceSeq?: number;
  heading?: string;
  createdAt: number;
  status?: StashedExcerptStatus;
  lastError?: string;
}

export interface LegacyUnsyncedDraft {
  storageKey: string;
  scope: NoteScope;
  key: string;
  markdown: string;
  updatedAt: number;
}

export interface FlushStashedResult {
  sent: number;
  failed: number;
  uncertain: number;
}

export interface LegacyDraftIdbAdapter {
  keys: () => Promise<readonly unknown[]>;
  get: (key: string) => Promise<unknown>;
  del: (key: string) => Promise<void>;
}

export interface NoteEntryState {
  scope: NoteScope;
  key: string;
  /** 磁盘上遗留的历史 note.md 正文（只读预览与一键迁入飞书用） */
  legacyMarkdown: string;
  loaded: boolean;
  loading: boolean;
  loadError: string;
  meta: NoteMeta | null;
  feishuReady: boolean | null;
  feishuHint: string;
  feishuBusy: boolean;
  feishuError: string;
  viewLoading: boolean;
  viewError: string;
  commentsLoading: boolean;
  commentsError: string;
}

export type NoteOpRunner = (
  req: OutboxRequest,
  qc: QueryClient | null,
  waitMs: number,
) => Promise<OpResult>;

export type RightRailTab = 'notes' | 'progress';

export interface NoteStoreState {
  /** 桌面工作区级唯一右侧辅助栏开关（合入「笔记」与「进度与产物」双 Tab） */
  globalOpen: boolean;
  /** 右侧辅助栏当前激活页签 */
  railTab: RightRailTab;
  /** 跟随聚焦窗格（auto）或锁定当前目标（pinned） */
  followMode: NoteFollowMode;
  /** 全局笔记栏当前/锁定目标 */
  activeTarget: NoteTargetRef | null;
  /** 桌面宽栏预设：default=520px，wide=640px */
  widthPreset: NoteWidthPreset;
  /** 手机端按页面键（topic:<k> / project:<k>）控制的半屏抽屉开关 */
  mobileOpenById: Record<string, boolean>;
  /** 话题页内的「本话题 | 专项总记」选择记忆 */
  scopeByTopic: Record<string, NoteScope>;
  /** 每个笔记的手动视图切换偏好（'edit' | 'read'） */
  viewModeById: Record<string, NoteViewMode>;
  /** 未绑定飞书文档时的待带入摘录（含失败/超时待确认项） */
  stashedById: Record<string, StashedFeishuExcerpt[]>;
  /** 升级前旧 TipTap 遗留在本机且尚未同步到服务端的草稿 */
  legacyDraftById: Record<string, LegacyUnsyncedDraft>;
  /** 从后端 doc_create 返回规范链接观测到的当前飞书租户域（用于私有化部署白名单） */
  tenantHost: string | null;
  entries: Record<string, NoteEntryState>;
}

export function buildNoteOutboxRequest(
  opId: string,
  scope: NoteScope,
  key: string,
  payload: NoteOpPayload,
): OutboxRequest {
  if (scope === 'topic') {
    return { op_id: opId, kind: 'note_op', topic_key: key, payload: { ...payload } };
  }
  return { op_id: opId, kind: 'note_op', project_key: key, payload: { ...payload } };
}

function readStoredWidthPreset(): NoteWidthPreset {
  if (typeof window === 'undefined') return 'default';
  try {
    return window.localStorage.getItem(WIDTH_PRESET_KEY) === 'wide' ? 'wide' : 'default';
  } catch {
    return 'default';
  }
}

function writeStoredWidthPreset(preset: NoteWidthPreset): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(WIDTH_PRESET_KEY, preset);
  } catch {
    /* 隐身模式静默降级 */
  }
}

const defaultNoteOpRunner: NoteOpRunner = async (req: OutboxRequest, qc: QueryClient | null, waitMs: number): Promise<OpResult> => {
  if (!qc) return { phase: 'unsent', message: '查询客户端未初始化' };
  const { sendOp } = await import('./sendOp');
  return sendOp(req, qc, undefined, undefined, waitMs);
};

const defaultLegacyIdb: LegacyDraftIdbAdapter = {
  keys: async (): Promise<readonly unknown[]> => (typeof indexedDB !== 'undefined' ? idbKeys() : []),
  get: async (key: string): Promise<unknown> => (typeof indexedDB !== 'undefined' ? idbGet(key) : undefined),
  del: async (key: string): Promise<void> => {
    if (typeof indexedDB !== 'undefined') await idbDel(key);
  },
};

let noteOpRunner: NoteOpRunner = defaultNoteOpRunner;
let legacyIdb: LegacyDraftIdbAdapter = defaultLegacyIdb;
let explicitScopeTag: string | null = null;
let scopeGeneration = 0;

const fetchingInFlight = new Map<string, Promise<NoteEntryState>>();
const viewInFlight = new Map<string, Promise<{ ok: boolean; view?: NoteDocView; message: string }>>();
const commentsInFlight = new Map<string, Promise<{ ok: boolean; comments?: NoteDocComments; message: string }>>();
const feishuInFlight = new Set<string>();
const stashFlushInFlight = new Set<string>();

function resolveScopeTag(): string {
  if (explicitScopeTag) return explicitScopeTag;
  if (typeof window !== 'undefined' && window.location) {
    const site: string = siteOf(window.location);
    const who: string = bootWho() ?? 'anon';
    return hash(`${site}\u0000${who}`);
  }
  return 'default';
}

function stashStorageKey(scope: NoteScope, key: string): string {
  return `${STASH_KEY_PREFIX}${resolveScopeTag()}:${noteKeyOf(scope, key)}`;
}

function legacyDraftStorageKey(scope: NoteScope, key: string, scopeTag = resolveScopeTag()): string {
  return `${LEGACY_DRAFT_KEY_PREFIX}${scopeTag}:${noteKeyOf(scope, key)}`;
}

function normalizeStashStatus(raw: unknown): StashedExcerptStatus | undefined {
  if (raw === 'pending' || raw === 'failed' || raw === 'uncertain') return raw;
  return undefined;
}

function readStoredStash(scope: NoteScope, key: string): StashedFeishuExcerpt[] {
  if (typeof window === 'undefined') return [];
  try {
    const raw: string | null = window.localStorage.getItem(stashStorageKey(scope, key));
    if (!raw) return [];
    const arr: unknown = JSON.parse(raw);
    if (!Array.isArray(arr)) return [];
    const out: StashedFeishuExcerpt[] = [];
    for (const item of arr) {
      if (!item || typeof item !== 'object') continue;
      const o = item as Partial<StashedFeishuExcerpt>;
      if (typeof o.id === 'string' && typeof o.excerpt === 'string' && o.excerpt.trim()) {
        const status: StashedExcerptStatus | undefined = normalizeStashStatus(o.status);
        out.push({
          id: o.id,
          excerpt: o.excerpt,
          ...(typeof o.sourceTopicKey === 'string' && o.sourceTopicKey ? { sourceTopicKey: o.sourceTopicKey } : {}),
          ...(typeof o.sourceSeq === 'number' && o.sourceSeq > 0 ? { sourceSeq: o.sourceSeq } : {}),
          ...(typeof o.heading === 'string' && o.heading ? { heading: o.heading } : {}),
          createdAt: typeof o.createdAt === 'number' ? o.createdAt : Date.now(),
          ...(status ? { status } : {}),
          ...(typeof o.lastError === 'string' && o.lastError ? { lastError: o.lastError } : {}),
        });
      }
    }
    return out;
  } catch {
    return [];
  }
}

function writeStoredStash(scope: NoteScope, key: string, list: readonly StashedFeishuExcerpt[]): void {
  if (typeof window === 'undefined') return;
  try {
    const k: string = stashStorageKey(scope, key);
    if (list.length === 0) window.localStorage.removeItem(k);
    else window.localStorage.setItem(k, JSON.stringify(list));
  } catch {
    /* 忽略配额错误 */
  }
}

function removeLocalStorageByPrefixes(prefixes: readonly string[]): void {
  if (typeof window === 'undefined') return;
  try {
    const ls = window.localStorage;
    const toRemove: string[] = [];
    for (let i = 0; i < ls.length; i += 1) {
      const k: string | null = ls.key(i);
      if (k && prefixes.some((p: string) => k.startsWith(p))) {
        toRemove.push(k);
      }
    }
    for (const k of toRemove) ls.removeItem(k);
  } catch {
    /* 忽略隐身或禁用存储异常 */
  }
}

function deleteLegacyLocalStorageKey(storageKey: string): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.removeItem(storageKey);
  } catch {
    /* 忽略存储异常 */
  }
}

async function deleteLegacyIdbKey(storageKey: string): Promise<void> {
  try {
    await legacyIdb.del(storageKey);
  } catch {
    /* 受限 WebView 下忽略 IDB 删除异常 */
  }
}

async function deleteLegacyDraftBoth(storageKey: string): Promise<void> {
  deleteLegacyLocalStorageKey(storageKey);
  await deleteLegacyIdbKey(storageKey);
}

async function removeAllLegacyIdbDrafts(): Promise<void> {
  try {
    const allKeys: readonly unknown[] = await legacyIdb.keys();
    for (const rawKey of allKeys) {
      if (typeof rawKey === 'string' && rawKey.startsWith(LEGACY_DRAFT_KEY_PREFIX)) {
        await deleteLegacyIdbKey(rawKey);
      }
    }
  } catch {
    /* 忽略受限环境 IDB 读取异常 */
  }
}

function parseLegacyDraftKey(rawKey: string): { tag: string; scope: NoteScope; key: string } | null {
  if (!rawKey.startsWith(LEGACY_DRAFT_KEY_PREFIX)) return null;
  const rest: string = rawKey.slice(LEGACY_DRAFT_KEY_PREFIX.length);
  const firstSep: number = rest.indexOf(':');
  if (firstSep <= 0) return null;
  const tag: string = rest.slice(0, firstSep);
  const afterTag: string = rest.slice(firstSep + 1);
  const secondSep: number = afterTag.indexOf(':');
  if (secondSep <= 0) return null;
  const rawScope: string = afterTag.slice(0, secondSep);
  const targetKey: string = afterTag.slice(secondSep + 1);
  if ((rawScope !== 'topic' && rawScope !== 'project') || !targetKey) return null;
  return { tag, scope: rawScope, key: targetKey };
}

interface ParsedLegacyRecord {
  markdown: string;
  dirty: boolean;
  updatedAt: number;
  pendingExcerpts: string[];
}

function parseLegacyDraftRecord(raw: unknown): ParsedLegacyRecord | null {
  let obj: unknown = raw;
  if (typeof raw === 'string') {
    try {
      obj = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (!obj || typeof obj !== 'object') return null;
  const r = obj as Record<string, unknown>;
  if (typeof r.markdown !== 'string') return null;
  const pendingExcerpts: string[] = [];
  if (Array.isArray(r.pendingExcerpts)) {
    for (const item of r.pendingExcerpts) {
      if (typeof item === 'string' && item.trim()) {
        pendingExcerpts.push(item.trim());
      } else if (item && typeof item === 'object' && typeof (item as { excerpt?: unknown }).excerpt === 'string') {
        const text: string = ((item as { excerpt: string }).excerpt).trim();
        if (text) pendingExcerpts.push(text);
      }
    }
  }
  return {
    markdown: r.markdown,
    dirty: r.dirty === true,
    updatedAt: typeof r.updatedAt === 'number' && Number.isFinite(r.updatedAt) ? r.updatedAt : 0,
    pendingExcerpts,
  };
}

function combineLegacyUnsyncedMarkdown(rec: ParsedLegacyRecord): string {
  const parts: string[] = [];
  if (rec.dirty && rec.markdown.trim()) {
    parts.push(rec.markdown.trim());
  }
  for (const ex of rec.pendingExcerpts) {
    parts.push(ex);
  }
  return parts.join('\n\n').trim();
}

function clearRuntimeMaps(): void {
  fetchingInFlight.clear();
  viewInFlight.clear();
  commentsInFlight.clear();
  feishuInFlight.clear();
  stashFlushInFlight.clear();
}

function tenantHostStorageKey(scopeTag = resolveScopeTag()): string {
  return `${TENANT_HOST_KEY_PREFIX}${scopeTag}`;
}

function readStoredTenantHost(scopeTag = resolveScopeTag()): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return normalizeFeishuTenantHost(window.localStorage.getItem(tenantHostStorageKey(scopeTag)));
  } catch {
    return null;
  }
}

function writeStoredTenantHost(host: string | null, scopeTag = resolveScopeTag()): void {
  if (typeof window === 'undefined') return;
  try {
    const k: string = tenantHostStorageKey(scopeTag);
    if (!host) window.localStorage.removeItem(k);
    else window.localStorage.setItem(k, host);
  } catch {
    /* 忽略配额错误 */
  }
}

/** 绑定当前站点与登录身份哈希，保证不同妙搭应用或切换账号后的笔记缓存与暂存摘录互不串台 */
export function setNoteDraftScope(site: string, who: string): void {
  const nextTag: string = hash(`${site}\u0000${who}`);
  setNoteDocCacheScope(nextTag);
  if (explicitScopeTag === nextTag) return;
  const hadPrevious: boolean = explicitScopeTag !== null;
  explicitScopeTag = nextTag;
  scopeGeneration += 1;
  const restoredTenant: string | null = readStoredTenantHost(nextTag);
  if (hadPrevious) {
    clearRuntimeMaps();
    useNoteStore.setState((s: NoteStoreState) => ({
      ...s,
      tenantHost: restoredTenant,
      entries: {},
      stashedById: {},
      legacyDraftById: {},
    }));
  } else if (restoredTenant && !useNoteStore.getState().tenantHost) {
    useNoteStore.setState({ tenantHost: restoredTenant });
  }
}

/** 退出登录或会话失效（401/403）时清理内存缓存、LRU 及浏览器本地旧草稿与暂存摘录 */
export async function clearNoteDraftScope(): Promise<void> {
  scopeGeneration += 1;
  explicitScopeTag = null;
  clearRuntimeMaps();
  clearNoteDocCache();
  useNoteStore.setState((s: NoteStoreState) => ({
    ...s,
    tenantHost: null,
    entries: {},
    stashedById: {},
    legacyDraftById: {},
  }));
  removeLocalStorageByPrefixes([LEGACY_DRAFT_KEY_PREFIX, STASH_KEY_PREFIX, TENANT_HOST_KEY_PREFIX]);
  await removeAllLegacyIdbDrafts();
}

export function setNoteTenantHost(hostOrUrl: string | null): void {
  const norm: string | null = normalizeFeishuTenantHost(hostOrUrl);
  useNoteStore.setState({ tenantHost: norm });
  writeStoredTenantHost(norm);
}

export function useNoteTenantHost(): string | null {
  return useNoteStore((s: NoteStoreState) => s.tenantHost);
}

function rememberTenantHostFromCanonicalUrl(url: string | undefined): void {
  if (!url) return;
  const norm: string | null = normalizeFeishuTenantHost(url);
  if (!norm) return;
  if (useNoteStore.getState().tenantHost !== norm) {
    useNoteStore.setState({ tenantHost: norm });
  }
  writeStoredTenantHost(norm);
}

function emptyEntry(scope: NoteScope, key: string): NoteEntryState {
  return {
    scope,
    key,
    legacyMarkdown: '',
    loaded: false,
    loading: false,
    loadError: '',
    meta: null,
    feishuReady: null,
    feishuHint: '',
    feishuBusy: false,
    feishuError: '',
    viewLoading: false,
    viewError: '',
    commentsLoading: false,
    commentsError: '',
  };
}

function asNoteResult(data: OpResult['data']): NoteOpResult | undefined {
  if (!data || typeof data !== 'object') return undefined;
  const o = data as Partial<NoteOpResult>;
  if (typeof o.action !== 'string' || typeof o.scope !== 'string') return undefined;
  return o as NoteOpResult;
}

function utf8Bytes(text: string): number {
  if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length;
  return text.length * 3;
}

export const useNoteStore = create<NoteStoreState>(() => ({
  globalOpen: false,
  railTab: 'notes',
  followMode: 'auto',
  activeTarget: null,
  widthPreset: readStoredWidthPreset(),
  mobileOpenById: {},
  scopeByTopic: {},
  viewModeById: {},
  stashedById: {},
  legacyDraftById: {},
  tenantHost: null,
  entries: {},
}));

function getEntry(scope: NoteScope, key: string): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore.getState().entries[id] ?? emptyEntry(scope, key);
}

function patchEntry(scope: NoteScope, key: string, patch: Partial<NoteEntryState>): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  const cur: NoteEntryState = useNoteStore.getState().entries[id] ?? emptyEntry(scope, key);
  const next: NoteEntryState = { ...cur, ...patch };
  useNoteStore.setState((s: NoteStoreState) => ({
    entries: { ...s.entries, [id]: next },
  }));
  return next;
}

const EMPTY_ENTRY_CACHE = new Map<string, NoteEntryState>();
const EMPTY_STASH: readonly StashedFeishuExcerpt[] = [];

function stableEmptyEntry(scope: NoteScope, key: string): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  let cached: NoteEntryState | undefined = EMPTY_ENTRY_CACHE.get(id);
  if (!cached) {
    if (EMPTY_ENTRY_CACHE.size >= 256) {
      const oldest: string | undefined = EMPTY_ENTRY_CACHE.keys().next().value;
      if (oldest !== undefined) EMPTY_ENTRY_CACHE.delete(oldest);
    }
    cached = emptyEntry(scope, key);
    EMPTY_ENTRY_CACHE.set(id, cached);
  }
  return cached;
}

export function selectNoteEntry(state: NoteStoreState, scope: NoteScope, key: string): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  return state.entries[id] ?? stableEmptyEntry(scope, key);
}

export function useNoteEntry(scope: NoteScope, key: string): NoteEntryState {
  return useNoteStore((s: NoteStoreState) => selectNoteEntry(s, scope, key));
}

/* ---------- 全局宽笔记栏、移动端抽屉、视图与宽度控制 ---------- */

export function setGlobalNoteRailOpen(open: boolean, target?: NoteTargetRef, tab?: RightRailTab): void {
  useNoteStore.setState((s: NoteStoreState) => ({
    globalOpen: open,
    ...(target ? { activeTarget: target } : {}),
    ...(tab ? { railTab: tab } : {}),
  }));
}

export function setGlobalRightRailTab(tab: RightRailTab): void {
  useNoteStore.setState({ railTab: tab });
}

/** 桌面顶栏或页头点击唯一右侧辅助栏的某一页签（笔记 / 进度与产物）：同目标同页签则收起，否则打开并切到该目标与页签 */
export function toggleGlobalRightRail(target: NoteTargetRef, tab: RightRailTab): boolean {
  const s: NoteStoreState = useNoteStore.getState();
  const sameTarget: boolean = Boolean(
    s.activeTarget
    && s.activeTarget.scope === target.scope
    && s.activeTarget.key === target.key,
  );
  if (s.globalOpen && sameTarget && s.railTab === tab) {
    useNoteStore.setState({ globalOpen: false });
    return false;
  }
  useNoteStore.setState({
    globalOpen: true,
    activeTarget: target,
    railTab: tab,
  });
  return true;
}

/** 桌面顶栏或分屏窗格头点击「笔记」：同目标同页签则收起，不同目标、不同页签或未打开则打开并切到该目标的笔记页签 */
export function toggleGlobalNoteRail(target: NoteTargetRef): boolean {
  return toggleGlobalRightRail(target, 'notes');
}

export function setGlobalNoteTarget(target: NoteTargetRef | null): void {
  const cur = useNoteStore.getState().activeTarget;
  if (
    cur?.scope === target?.scope
    && cur?.key === target?.key
    && cur?.topicKey === target?.topicKey
    && cur?.projectKey === target?.projectKey
    && cur?.fixedScope === target?.fixedScope
  ) {
    return;
  }
  useNoteStore.setState({ activeTarget: target });
}

export function setNoteFollowMode(mode: NoteFollowMode, pinTarget?: NoteTargetRef | null): void {
  useNoteStore.setState((s: NoteStoreState) => ({
    followMode: mode,
    ...(pinTarget !== undefined ? { activeTarget: pinTarget } : s.activeTarget ? {} : {}),
  }));
}

export function toggleNoteFollowMode(currentTarget: NoteTargetRef | null): NoteFollowMode {
  const s: NoteStoreState = useNoteStore.getState();
  const next: NoteFollowMode = s.followMode === 'pinned' ? 'auto' : 'pinned';
  useNoteStore.setState({
    followMode: next,
    ...(next === 'pinned' && currentTarget ? { activeTarget: currentTarget } : {}),
  });
  return next;
}

export function setNoteWidthPreset(preset: NoteWidthPreset, persist = true): void {
  useNoteStore.setState({ widthPreset: preset });
  if (persist) writeStoredWidthPreset(preset);
}

export function toggleNoteWidthPreset(): NoteWidthPreset {
  const next: NoteWidthPreset = useNoteStore.getState().widthPreset === 'wide' ? 'default' : 'wide';
  setNoteWidthPreset(next, true);
  return next;
}

export function setMobileNoteOpen(scope: NoteScope, key: string, open: boolean): void {
  const id: string = noteKeyOf(scope, key);
  useNoteStore.setState((s: NoteStoreState) => ({
    mobileOpenById: { ...s.mobileOpenById, [id]: open },
  }));
}

export function toggleMobileNoteOpen(scope: NoteScope, key: string): boolean {
  const id: string = noteKeyOf(scope, key);
  const next: boolean = !useNoteStore.getState().mobileOpenById[id];
  setMobileNoteOpen(scope, key, next);
  return next;
}

export function useMobileNoteOpen(scope: NoteScope, key: string): boolean {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore((s: NoteStoreState) => Boolean(s.mobileOpenById[id]));
}

export function setNoteScopeForTopic(topicKey: string, scope: NoteScope): void {
  if (!topicKey) return;
  useNoteStore.setState((s: NoteStoreState) => ({
    scopeByTopic: { ...s.scopeByTopic, [topicKey]: scope },
  }));
}

export function useNoteScopeForTopic(topicKey: string, hasProject: boolean): NoteScope {
  return useNoteStore((s: NoteStoreState) => {
    if (!hasProject) return 'topic';
    return s.scopeByTopic[topicKey] ?? 'topic';
  });
}

export function setNoteViewMode(scope: NoteScope, key: string, mode: NoteViewMode): void {
  const id: string = noteKeyOf(scope, key);
  useNoteStore.setState((s: NoteStoreState) => ({
    viewModeById: { ...s.viewModeById, [id]: mode },
  }));
}

export function useNoteViewMode(scope: NoteScope, key: string): NoteViewMode | undefined {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore((s: NoteStoreState) => s.viewModeById[id]);
}

export function useGlobalNoteRailState(): {
  open: boolean;
  railTab: RightRailTab;
  followMode: NoteFollowMode;
  activeTarget: NoteTargetRef | null;
  widthPreset: NoteWidthPreset;
} {
  const open = useNoteStore((s: NoteStoreState) => s.globalOpen);
  const railTab = useNoteStore((s: NoteStoreState) => s.railTab);
  const followMode = useNoteStore((s: NoteStoreState) => s.followMode);
  const activeTarget = useNoteStore((s: NoteStoreState) => s.activeTarget);
  const widthPreset = useNoteStore((s: NoteStoreState) => s.widthPreset);
  return { open, railTab, followMode, activeTarget, widthPreset };
}

/* ---------- 未绑定态暂存摘录管理（按 id 合并防多标签覆盖） ---------- */

function mergeStashLists(
  primary: readonly StashedFeishuExcerpt[],
  secondary: readonly StashedFeishuExcerpt[],
): StashedFeishuExcerpt[] {
  const map = new Map<string, StashedFeishuExcerpt>();
  for (const item of primary) map.set(item.id, item);
  for (const item of secondary) {
    if (!map.has(item.id)) map.set(item.id, item);
  }
  return Array.from(map.values());
}

function readMergedStash(scope: NoteScope, key: string): StashedFeishuExcerpt[] {
  const id: string = noteKeyOf(scope, key);
  const mem: StashedFeishuExcerpt[] | undefined = useNoteStore.getState().stashedById[id];
  const stored: StashedFeishuExcerpt[] = readStoredStash(scope, key);
  if (mem === undefined) {
    if (stored.length > 0) {
      useNoteStore.setState((s: NoteStoreState) => ({
        stashedById: { ...s.stashedById, [id]: stored },
      }));
    }
    return stored;
  }
  return mergeStashLists(mem, stored);
}

export function addStashedExcerpt(
  scope: NoteScope,
  key: string,
  item: Omit<StashedFeishuExcerpt, 'id' | 'createdAt'>,
): StashedFeishuExcerpt[] {
  const id: string = noteKeyOf(scope, key);
  const prev: StashedFeishuExcerpt[] = readMergedStash(scope, key);
  const nextItem: StashedFeishuExcerpt = {
    ...item,
    id: makeNoteOpId(),
    createdAt: Date.now(),
    status: item.status ?? 'pending',
  };
  const next: StashedFeishuExcerpt[] = [...prev, nextItem];
  useNoteStore.setState((s: NoteStoreState) => ({
    stashedById: { ...s.stashedById, [id]: next },
  }));
  writeStoredStash(scope, key, next);
  return next;
}

export function removeStashedExcerpt(scope: NoteScope, key: string, excerptId: string): void {
  const id: string = noteKeyOf(scope, key);
  const prev: StashedFeishuExcerpt[] = readMergedStash(scope, key);
  const next: StashedFeishuExcerpt[] = prev.filter((x: StashedFeishuExcerpt) => x.id !== excerptId);
  useNoteStore.setState((s: NoteStoreState) => ({
    stashedById: { ...s.stashedById, [id]: next },
  }));
  writeStoredStash(scope, key, next);
}

export function clearStashedExcerpts(scope: NoteScope, key: string): void {
  const id: string = noteKeyOf(scope, key);
  useNoteStore.setState((s: NoteStoreState) => ({
    stashedById: { ...s.stashedById, [id]: [] },
  }));
  writeStoredStash(scope, key, []);
}

export function useStashedExcerpts(scope: NoteScope, key: string): readonly StashedFeishuExcerpt[] {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore((s: NoteStoreState) => s.stashedById[id] ?? EMPTY_STASH);
}

/* ---------- 退役 TipTap 旧本地草稿空闲扫描、展示、迁入与清理 ---------- */

export function useLegacyNoteDraft(scope: NoteScope, key: string): LegacyUnsyncedDraft | null {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore((s: NoteStoreState) => s.legacyDraftById[id] ?? null);
}

/**
 * 拿到站点与登录身份后在空闲时扫描 localStorage 与默认 IndexedDB（idb-keyval）中的旧 TipTap 草稿（covey.note.v2:*）：
 * - 本身份下存在未同步改动（dirty:true 或未合入暂存摘录）且内容非空的，登记进 legacyDraftById 供空态展示「本机未同步草稿」；
 * - 其余已同步、空白、格式损坏或异身份遗留键立即清理，避免明文长期滞留浏览器。
 */
export async function scanAndCleanLegacyNoteDrafts(
  site?: string,
  who?: string,
): Promise<{ found: number; cleaned: number }> {
  const gen: number = scopeGeneration;
  const currentTag: string = site !== undefined && who !== undefined
    ? hash(`${site}\u0000${who}`)
    : resolveScopeTag();

  const lsRecords = new Map<string, ParsedLegacyRecord | null>();
  if (typeof window !== 'undefined') {
    try {
      const ls = window.localStorage;
      for (let i = 0; i < ls.length; i += 1) {
        const k: string | null = ls.key(i);
        if (k && k.startsWith(LEGACY_DRAFT_KEY_PREFIX)) {
          lsRecords.set(k, parseLegacyDraftRecord(ls.getItem(k)));
        }
      }
    } catch {
      /* 忽略隐身模式读取异常 */
    }
  }

  const idbRecords = new Map<string, ParsedLegacyRecord | null>();
  try {
    const rawKeys: readonly unknown[] = await legacyIdb.keys();
    for (const rk of rawKeys) {
      if (typeof rk !== 'string' || !rk.startsWith(LEGACY_DRAFT_KEY_PREFIX)) continue;
      const val: unknown = await legacyIdb.get(rk);
      idbRecords.set(rk, parseLegacyDraftRecord(val));
    }
  } catch {
    /* 受限 WebView 下忽略 IDB 读取异常 */
  }

  if (gen !== scopeGeneration) return { found: 0, cleaned: 0 };

  const allKeys = new Set<string>([...lsRecords.keys(), ...idbRecords.keys()]);
  const discovered: Record<string, LegacyUnsyncedDraft> = {};
  let cleaned = 0;

  for (const storageKey of allKeys) {
    const parsedKey = parseLegacyDraftKey(storageKey);
    if (!parsedKey || parsedKey.tag !== currentTag) {
      await deleteLegacyDraftBoth(storageKey);
      cleaned += 1;
      continue;
    }

    const lsRec: ParsedLegacyRecord | null = lsRecords.get(storageKey) ?? null;
    const idbRec: ParsedLegacyRecord | null = idbRecords.get(storageKey) ?? null;
    const winner: ParsedLegacyRecord | null = lsRec && idbRec
      ? (lsRec.updatedAt >= idbRec.updatedAt ? lsRec : idbRec)
      : (lsRec ?? idbRec);

    const unsyncedMd: string = winner ? combineLegacyUnsyncedMarkdown(winner) : '';
    if (!winner || !unsyncedMd) {
      await deleteLegacyDraftBoth(storageKey);
      cleaned += 1;
      continue;
    }

    const id: string = noteKeyOf(parsedKey.scope, parsedKey.key);
    const loadedEntry: NoteEntryState | undefined = useNoteStore.getState().entries[id];
    if (loadedEntry?.loaded && loadedEntry.legacyMarkdown.trim() === unsyncedMd) {
      await deleteLegacyDraftBoth(storageKey);
      cleaned += 1;
      continue;
    }

    discovered[id] = {
      storageKey,
      scope: parsedKey.scope,
      key: parsedKey.key,
      markdown: unsyncedMd,
      updatedAt: winner.updatedAt,
    };
  }

  if (gen !== scopeGeneration) return { found: 0, cleaned };

  useNoteStore.setState((s: NoteStoreState) => ({
    ...s,
    legacyDraftById: discovered,
  }));

  return { found: Object.keys(discovered).length, cleaned };
}

/** 丢弃并清理指定笔记的旧本地未同步草稿（同时删 localStorage 与 IndexedDB） */
export async function discardLegacyNoteDraft(scope: NoteScope, key: string): Promise<void> {
  const id: string = noteKeyOf(scope, key);
  const draft: LegacyUnsyncedDraft | undefined = useNoteStore.getState().legacyDraftById[id];
  const storageKey: string = draft?.storageKey ?? legacyDraftStorageKey(scope, key);
  useNoteStore.setState((s: NoteStoreState) => {
    if (!s.legacyDraftById[id]) return s;
    const next = { ...s.legacyDraftById };
    delete next[id];
    return { ...s, legacyDraftById: next };
  });
  await deleteLegacyDraftBoth(storageKey);
}

/* ---------- 跨窗格「填入底部输入框」通道 ---------- */

type ComposerAppendListener = (text: string) => void;
const composerListeners = new Map<string, Set<ComposerAppendListener>>();

export function dispatchNoteComposerInsert(topicKey: string, text: string): boolean {
  const clean: string = text.trim();
  if (!topicKey || !clean) return false;
  const subs: Set<ComposerAppendListener> | undefined = composerListeners.get(topicKey);
  if (subs && subs.size > 0) {
    subs.forEach((fn: ComposerAppendListener) => fn(clean));
    return true;
  }
  // 目标对话页此刻未挂载时直接落入草稿存储，切过去立即可见
  setDraft(topicKey, appendToDraftMarkdown(getDraft(topicKey), clean));
  return true;
}

export function useNoteComposerAppendSignal(topicKey: string): { id: number; topicKey: string; text: string } | null {
  const [sig, setSig] = useState<{ id: number; topicKey: string; text: string } | null>(null);
  useEffect(() => {
    setSig(null);
    if (!topicKey) return undefined;
    let set = composerListeners.get(topicKey);
    if (!set) {
      set = new Set<ComposerAppendListener>();
      composerListeners.set(topicKey, set);
    }
    const handler: ComposerAppendListener = (text: string): void => {
      setSig((prev) => ({ id: (prev?.id ?? 0) + 1, topicKey, text }));
    };
    set.add(handler);
    return () => {
      const cur = composerListeners.get(topicKey);
      cur?.delete(handler);
      if (cur && cur.size === 0) composerListeners.delete(topicKey);
    };
  }, [topicKey]);
  return sig;
}

/* ---------- 飞书直连后端动作 ---------- */

export async function fetchNote(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean },
): Promise<NoteEntryState> {
  if (!key) return emptyEntry(scope, key);
  const id: string = noteKeyOf(scope, key);
  readMergedStash(scope, key);
  const running = fetchingInFlight.get(id);
  if (running && !opts?.force) return running;

  const task = (async (): Promise<NoteEntryState> => {
    patchEntry(scope, key, { loading: true, loadError: '' });
    let lastError = '';
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, { action: 'fetch', scope });
      const res: OpResult = await noteOpRunner(req, qc, NOTE_OP_WAIT_MS);
      if (res.phase !== 'done') {
        lastError = res.message || '暂时没读到笔记状态，请点重试';
        break;
      }
      const data: NoteOpResult | undefined = asNoteResult(res.data);
      if (data) {
        const legacyMd: string = typeof data.markdown === 'string' ? data.markdown.trim() : '';
        const draft: LegacyUnsyncedDraft | undefined = useNoteStore.getState().legacyDraftById[id];
        if (draft && draft.markdown.trim() === legacyMd) {
          void discardLegacyNoteDraft(scope, key);
        }
        return patchEntry(scope, key, {
          legacyMarkdown: legacyMd,
          loaded: true,
          loading: false,
          loadError: '',
          meta: data.meta ?? null,
          feishuReady: typeof data.feishu_ready === 'boolean' ? data.feishu_ready : getEntry(scope, key).feishuReady,
          feishuHint: typeof data.feishu_hint === 'string' ? data.feishu_hint : getEntry(scope, key).feishuHint,
        });
      }
      lastError = '拉取回执缺少笔记状态，请点重试';
    }
    return patchEntry(scope, key, {
      loading: false,
      loadError: lastError || '暂时没读到笔记状态',
    });
  })();

  fetchingInFlight.set(id, task);
  try {
    return await task;
  } finally {
    if (fetchingInFlight.get(id) === task) fetchingInFlight.delete(id);
  }
}

export function formatStashedFlushSummary(res: FlushStashedResult): string {
  const parts: string[] = [];
  if (res.sent > 0) parts.push(`已带入 ${res.sent} 条暂存摘录`);
  if (res.failed > 0) parts.push(`${res.failed} 条带入失败（可重试）`);
  if (res.uncertain > 0) parts.push(`${res.uncertain} 条等待超时待确认（请先去飞书核对，不会自动重发）`);
  return parts.join('，');
}

/**
 * 将暂存摘录依次带入已绑定的飞书文档末尾：
 * - 区分成功（sent）、明确失败（failed，可重试）与等待超时（uncertain，标为待确认且默认不自动重发）；
 * - 写回前重新读取 localStorage 与当前内存按 id 合并，避免覆盖期间其他标签页新写入的暂存条目。
 */
async function flushStashedExcerptsToDoc(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { excerptId?: string; includeUncertain?: boolean },
): Promise<FlushStashedResult> {
  const id: string = noteKeyOf(scope, key);
  const snapshot: StashedFeishuExcerpt[] = [...readMergedStash(scope, key)];
  if (!snapshot.length) return { sent: 0, failed: 0, uncertain: 0 };

  const targets: StashedFeishuExcerpt[] = snapshot.filter((item: StashedFeishuExcerpt) => {
    if (opts?.excerptId && item.id !== opts.excerptId) return false;
    if (item.status === 'uncertain' && !opts?.includeUncertain) return false;
    return true;
  });
  if (!targets.length) return { sent: 0, failed: 0, uncertain: 0 };

  let sent = 0;
  let failed = 0;
  let uncertain = 0;
  const outcomes = new Map<string, { outcome: 'sent' | 'failed' | 'uncertain'; error?: string }>();

  for (const item of targets) {
    const res = await runAppendExcerptOp(scope, key, {
      excerpt: item.excerpt,
      sourceTopicKey: item.sourceTopicKey,
      sourceSeq: item.sourceSeq,
    }, qc);
    if (res.ok) {
      sent += 1;
      outcomes.set(item.id, { outcome: 'sent' });
    } else if (res.timeout) {
      uncertain += 1;
      outcomes.set(item.id, { outcome: 'uncertain', error: res.message });
    } else {
      failed += 1;
      outcomes.set(item.id, { outcome: 'failed', error: res.message });
    }
  }

  // 重新合并期间当前标签或其他标签页新写入的条目，按 id 逐条更新本次处理结果
  const latestMem: StashedFeishuExcerpt[] = useNoteStore.getState().stashedById[id] ?? [];
  const latestStored: StashedFeishuExcerpt[] = readStoredStash(scope, key);
  const combined: StashedFeishuExcerpt[] = mergeStashLists(mergeStashLists(latestMem, latestStored), snapshot);
  const remaining: StashedFeishuExcerpt[] = [];
  for (const item of combined) {
    const out = outcomes.get(item.id);
    if (!out) {
      remaining.push(item);
      continue;
    }
    if (out.outcome === 'sent') continue;
    remaining.push({
      ...item,
      status: out.outcome,
      ...(out.error ? { lastError: out.error } : {}),
    });
  }

  useNoteStore.setState((s: NoteStoreState) => ({
    stashedById: { ...s.stashedById, [id]: remaining },
  }));
  writeStoredStash(scope, key, remaining);
  return { sent, failed, uncertain };
}

/** 已绑定飞书文档后手动重试未带入的暂存摘录（默认跳过待确认项，仅显式传 includeUncertain 时才重发单条待确认项） */
export async function retryStashedExcerpts(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { excerptId?: string; includeUncertain?: boolean },
): Promise<FlushStashedResult & { ok: boolean; message: string }> {
  const id: string = noteKeyOf(scope, key);
  if (stashFlushInFlight.has(id) || feishuInFlight.has(id) || getEntry(scope, key).feishuBusy) {
    return { ok: false, sent: 0, failed: 0, uncertain: 0, message: '飞书文档操作正在处理，请稍候' };
  }
  stashFlushInFlight.add(id);
  try {
    const res: FlushStashedResult = await flushStashedExcerptsToDoc(scope, key, qc, opts);
    const summary: string = formatStashedFlushSummary(res);
    if (!summary) {
      return { ok: true, ...res, message: '当前没有可自动重试的暂存摘录' };
    }
    return { ok: res.failed === 0 && res.uncertain === 0, ...res, message: summary };
  } finally {
    stashFlushInFlight.delete(id);
  }
}

export async function createFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { title?: string; parentToken?: string },
): Promise<{
  ok: boolean;
  timeout?: boolean;
  message: string;
  doc?: NoteOpDoc;
  stashedSent?: number;
  stashedFailed?: number;
  stashedUncertain?: number;
}> {
  const id: string = noteKeyOf(scope, key);
  if (feishuInFlight.has(id) || getEntry(scope, key).feishuBusy) {
    return { ok: false, message: '飞书文档操作正在处理，请稍候' };
  }
  feishuInFlight.add(id);
  patchEntry(scope, key, { feishuBusy: true, feishuError: '' });
  try {
    const payload: NoteOpPayload = {
      action: 'doc_create',
      scope,
      ...(opts?.title?.trim() ? { title: opts.title.trim() } : {}),
      ...(opts?.parentToken?.trim() ? { parent_token: opts.parentToken.trim() } : {}),
    };
    const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      const msg = '创建请求已提交但等待超时，文档可能已在飞书生成，请先去飞书云空间确认，避免重复创建';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, timeout: true, message: msg };
    }
    if (res.phase !== 'done') {
      const msg: string = res.message || '创建飞书文档失败';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, message: msg };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    rememberTenantHostFromCanonicalUrl(data?.doc?.url ?? data?.meta?.feishu?.doc_url);
    patchEntry(scope, key, {
      feishuError: '',
      loaded: true,
      ...(data?.meta ? { meta: data.meta } : {}),
      ...(typeof data?.feishu_ready === 'boolean' ? { feishuReady: data.feishu_ready } : {}),
      ...(typeof data?.feishu_hint === 'string' ? { feishuHint: data.feishu_hint } : {}),
    });
    const flushed: FlushStashedResult = await flushStashedExcerptsToDoc(scope, key, qc);
    const flushSummary: string = formatStashedFlushSummary(flushed);
    const extra: string = flushSummary ? `，${flushSummary}` : '';
    return {
      ok: true,
      message: `${res.message || '已创建并关联飞书文档'}${extra}`,
      doc: data?.doc,
      stashedSent: flushed.sent,
      stashedFailed: flushed.failed,
      stashedUncertain: flushed.uncertain,
    };
  } finally {
    feishuInFlight.delete(id);
    patchEntry(scope, key, { feishuBusy: false });
  }
}

/** 一键迁入旧 TipTap 本机未同步草稿：创建飞书文档后追加本机草稿，成功后彻底清理旧存储键，失败/超时转入暂存栏可重试 */
export async function migrateLegacyNoteDraft(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { title?: string; parentToken?: string },
): Promise<{
  ok: boolean;
  timeout?: boolean;
  message: string;
  doc?: NoteOpDoc;
  stashedSent?: number;
  stashedFailed?: number;
  stashedUncertain?: number;
}> {
  const id: string = noteKeyOf(scope, key);
  const draft: LegacyUnsyncedDraft | undefined = useNoteStore.getState().legacyDraftById[id];
  if (!draft || !draft.markdown.trim()) {
    return { ok: false, message: '未找到待迁入的本机未同步草稿' };
  }
  const hadServerLegacy: boolean = Boolean(getEntry(scope, key).legacyMarkdown.trim());
  const serverLegacyMd: string = getEntry(scope, key).legacyMarkdown.trim();
  const created = await createFeishuNoteDoc(scope, key, qc, opts);
  if (!created.ok) return created;

  const cleanDraft: string = draft.markdown.trim();
  if (cleanDraft === serverLegacyMd) {
    await discardLegacyNoteDraft(scope, key);
    return created;
  }

  const chunk: string = hadServerLegacy ? `### 本机未同步草稿\n\n${cleanDraft}` : cleanDraft;
  const appendRes = await runAppendExcerptOp(scope, key, { excerpt: chunk }, qc);
  if (appendRes.ok) {
    await discardLegacyNoteDraft(scope, key);
    const extra: string = formatStashedFlushSummary({
      sent: created.stashedSent ?? 0,
      failed: created.stashedFailed ?? 0,
      uncertain: created.stashedUncertain ?? 0,
    });
    return {
      ...created,
      message: `已创建飞书文档并迁入本机未同步草稿${extra ? `，${extra}` : ''}`,
    };
  }

  const nextStatus: StashedExcerptStatus = appendRes.timeout ? 'uncertain' : 'failed';
  addStashedExcerpt(scope, key, {
    excerpt: chunk,
    heading: '本机未同步草稿',
    status: nextStatus,
    lastError: appendRes.message,
  });
  await discardLegacyNoteDraft(scope, key);
  return {
    ...created,
    timeout: appendRes.timeout,
    stashedFailed: (created.stashedFailed ?? 0) + (nextStatus === 'failed' ? 1 : 0),
    stashedUncertain: (created.stashedUncertain ?? 0) + (nextStatus === 'uncertain' ? 1 : 0),
    message: appendRes.timeout
      ? '已创建飞书文档，本机未同步草稿追加等待超时（已标为待确认，请先去飞书核对）'
      : `已创建飞书文档，但本机未同步草稿追加失败（${appendRes.message}），请在未带入列表点击重试`,
  };
}

export async function bindFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  docUrl: string,
  qc: QueryClient | null,
): Promise<{
  ok: boolean;
  timeout?: boolean;
  message: string;
  doc?: NoteOpDoc;
  stashedSent?: number;
  stashedFailed?: number;
  stashedUncertain?: number;
}> {
  const id: string = noteKeyOf(scope, key);
  if (feishuInFlight.has(id) || getEntry(scope, key).feishuBusy) {
    return { ok: false, message: '飞书文档操作正在处理，请稍候' };
  }
  feishuInFlight.add(id);
  patchEntry(scope, key, { feishuBusy: true, feishuError: '' });
  try {
    const payload: NoteOpPayload = {
      action: 'doc_bind',
      scope,
      doc_url: docUrl.trim(),
    };
    const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      const msg = '关联请求已提交但等待超时，请稍后刷新笔记或去飞书确认是否已生效';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, timeout: true, message: msg };
    }
    if (res.phase !== 'done') {
      const msg: string = res.message || '关联飞书文档失败';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, message: msg };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    patchEntry(scope, key, {
      feishuError: '',
      loaded: true,
      ...(data?.meta ? { meta: data.meta } : {}),
      ...(typeof data?.feishu_ready === 'boolean' ? { feishuReady: data.feishu_ready } : {}),
    });
    const flushed: FlushStashedResult = await flushStashedExcerptsToDoc(scope, key, qc);
    const flushSummary: string = formatStashedFlushSummary(flushed);
    const extra: string = flushSummary ? `，${flushSummary}` : '';
    return {
      ok: true,
      message: `${res.message || '已关联飞书文档'}${extra}`,
      doc: data?.doc,
      stashedSent: flushed.sent,
      stashedFailed: flushed.failed,
      stashedUncertain: flushed.uncertain,
    };
  } finally {
    feishuInFlight.delete(id);
    patchEntry(scope, key, { feishuBusy: false });
  }
}

export async function unbindFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
): Promise<{ ok: boolean; timeout?: boolean; message: string }> {
  const id: string = noteKeyOf(scope, key);
  const cur: NoteEntryState = getEntry(scope, key);
  if (feishuInFlight.has(id) || cur.feishuBusy) {
    return { ok: false, message: '飞书文档操作正在处理，请稍候' };
  }
  const docToken: string | undefined = cur.meta?.feishu?.doc_token;
  feishuInFlight.add(id);
  patchEntry(scope, key, { feishuBusy: true, feishuError: '' });
  try {
    const payload: NoteOpPayload = {
      action: 'doc_unbind',
      scope,
      ...(docToken ? { doc_token: docToken } : {}),
    };
    const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      const msg = '解除关联等待超时，请稍后刷新笔记确认状态';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, timeout: true, message: msg };
    }
    if (res.phase !== 'done') {
      const msg: string = res.message || '解除关联失败';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, message: msg };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    const nextMeta: NoteMeta | null = data?.meta
      ? data.meta
      : cur.meta
        ? { ...cur.meta, feishu: undefined }
        : null;
    patchEntry(scope, key, {
      meta: nextMeta,
      feishuError: '',
      viewError: '',
      commentsError: '',
    });
    return { ok: true, message: res.message || '已解除关联（飞书里的文档未删除）' };
  } finally {
    feishuInFlight.delete(id);
    patchEntry(scope, key, { feishuBusy: false });
  }
}

/** 读取飞书精读正文（先命中 12 篇 LRU 缓存，切签被卸载后再切回零重复拉取） */
export async function fetchFeishuDocView(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean; docToken?: string },
): Promise<{ ok: boolean; view?: NoteDocView; message: string; fromCache?: boolean }> {
  const cur: NoteEntryState = getEntry(scope, key);
  const docToken: string = opts?.docToken || cur.meta?.feishu?.doc_token || '';
  if (!docToken) {
    return { ok: false, message: '尚未关联飞书文档' };
  }
  if (!opts?.force) {
    const cached = getCachedNoteDoc(scope, key, docToken);
    if (cached?.view && !cached.viewStale) {
      return { ok: true, view: cached.view, message: '已命中缓存', fromCache: true };
    }
  }
  const reqKey = `${noteKeyOf(scope, key)}:${docToken}`;
  const existing = viewInFlight.get(reqKey);
  if (existing && !opts?.force) return existing;

  const task = (async (): Promise<{ ok: boolean; view?: NoteDocView; message: string }> => {
    patchEntry(scope, key, { viewLoading: true, viewError: '' });
    try {
      const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, { action: 'doc_fetch_view', scope });
      const res: OpResult = await noteOpRunner(req, qc, FEISHU_OP_WAIT_MS);
      if (res.phase !== 'done') {
        const msg: string = res.message || '读取飞书文档正文失败，请重试或直接去飞书打开';
        patchEntry(scope, key, { viewError: msg });
        return { ok: false, message: msg };
      }
      const data: NoteOpResult | undefined = asNoteResult(res.data);
      if (!data?.view || typeof data.view.markdown !== 'string') {
        const msg = '飞书精读回执缺少正文内容，请点击重试';
        patchEntry(scope, key, { viewError: msg });
        return { ok: false, message: msg };
      }
      setCachedNoteDocView(scope, key, docToken, data.view);
      patchEntry(scope, key, { viewError: '' });
      return { ok: true, view: data.view, message: res.message || '已读取飞书文档' };
    } finally {
      patchEntry(scope, key, { viewLoading: false });
    }
  })();

  viewInFlight.set(reqKey, task);
  try {
    return await task;
  } finally {
    if (viewInFlight.get(reqKey) === task) viewInFlight.delete(reqKey);
  }
}

/** 读取飞书文档评论（先命中 12 篇 LRU 缓存） */
export async function fetchFeishuDocComments(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean; docToken?: string },
): Promise<{ ok: boolean; comments?: NoteDocComments; message: string; fromCache?: boolean }> {
  const cur: NoteEntryState = getEntry(scope, key);
  const docToken: string = opts?.docToken || cur.meta?.feishu?.doc_token || '';
  if (!docToken) {
    return { ok: false, message: '尚未关联飞书文档' };
  }
  if (!opts?.force) {
    const cached = getCachedNoteDoc(scope, key, docToken);
    if (cached?.comments) {
      return { ok: true, comments: cached.comments, message: '已命中缓存', fromCache: true };
    }
  }
  const reqKey = `${noteKeyOf(scope, key)}:${docToken}`;
  const existing = commentsInFlight.get(reqKey);
  if (existing && !opts?.force) return existing;

  const task = (async (): Promise<{ ok: boolean; comments?: NoteDocComments; message: string }> => {
    patchEntry(scope, key, { commentsLoading: true, commentsError: '' });
    try {
      const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, { action: 'doc_comments', scope });
      const res: OpResult = await noteOpRunner(req, qc, FEISHU_OP_WAIT_MS);
      if (res.phase !== 'done') {
        const msg: string = res.message || '读取飞书评论失败，请重试';
        patchEntry(scope, key, { commentsError: msg });
        return { ok: false, message: msg };
      }
      const data: NoteOpResult | undefined = asNoteResult(res.data);
      if (!data?.comments) {
        const msg = '飞书评论回执缺少列表数据，请重试';
        patchEntry(scope, key, { commentsError: msg });
        return { ok: false, message: msg };
      }
      setCachedNoteDocComments(scope, key, docToken, data.comments);
      patchEntry(scope, key, { commentsError: '' });
      return { ok: true, comments: data.comments, message: res.message || '已读取飞书评论' };
    } finally {
      patchEntry(scope, key, { commentsLoading: false });
    }
  })();

  commentsInFlight.set(reqKey, task);
  try {
    return await task;
  } finally {
    if (commentsInFlight.get(reqKey) === task) commentsInFlight.delete(reqKey);
  }
}

async function runAppendExcerptOp(
  scope: NoteScope,
  key: string,
  opts: { excerpt: string; sourceTopicKey?: string; sourceSeq?: number },
  qc: QueryClient | null,
): Promise<{ ok: boolean; timeout?: boolean; message: string; doc?: NoteOpDoc }> {
  const clean: string = opts.excerpt.trim();
  if (!clean) return { ok: false, message: '摘录内容不能为空' };
  if (utf8Bytes(clean) > NOTE_MAX_BYTES) {
    return { ok: false, message: '摘录内容超过 200 KB 上限' };
  }
  const srcTopic: string | undefined = opts.sourceTopicKey?.trim() || undefined;
  const srcSeq: number | undefined = typeof opts.sourceSeq === 'number' && Number.isFinite(opts.sourceSeq) && opts.sourceSeq > 0
    ? Math.round(opts.sourceSeq)
    : undefined;
  const payload: NoteOpPayload = {
    action: 'doc_append_excerpt',
    scope,
    excerpt: clean,
    ...(srcTopic ? { source_topic_key: srcTopic } : {}),
    ...(srcSeq && (srcTopic || scope === 'topic') ? { source_seq: srcSeq } : {}),
  };
  const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
  if (res.phase === 'timeout') {
    return { ok: false, timeout: true, message: '追加请求等待超时，摘录可能已写入飞书，请先去飞书文档确认' };
  }
  if (res.phase !== 'done') {
    return { ok: false, message: res.message || '追加摘录到飞书失败' };
  }
  const data: NoteOpResult | undefined = asNoteResult(res.data);
  const token: string = data?.doc?.token || getEntry(scope, key).meta?.feishu?.doc_token || '';
  if (token) markNoteDocViewStale(scope, key, token);
  return { ok: true, message: res.message || '已追加到飞书文档', doc: data?.doc };
}

/**
 * 左侧对话划词点「记入笔记」：
 * - 已绑定飞书文档 → 直调 doc_append_excerpt 追加到飞书末尾（带原话题与真实轮次号）；
 * - 未绑定飞书文档 → 暂存到空态预览区，点创建/关联后立刻自动带入；
 * - 尚未载入笔记状态时先拉一次 fetchNote 再分流。
 */
export async function appendExcerptToNote(
  scope: NoteScope,
  key: string,
  opts: {
    excerpt: string;
    sourceTopicKey?: string;
    sourceSeq?: number;
    heading?: string;
    openRailTarget?: NoteTargetRef;
    openMobile?: boolean;
  },
  qc: QueryClient | null,
): Promise<{ ok: boolean; mode: 'feishu' | 'stashed' | 'failed'; timeout?: boolean; message: string }> {
  if (!key || !opts.excerpt.trim()) return { ok: false, mode: 'failed', message: '摘录内容不能为空' };
  if (opts.openRailTarget) {
    setGlobalNoteRailOpen(true, opts.openRailTarget);
  }
  if (opts.openMobile) {
    setMobileNoteOpen(scope, key, true);
  }

  let cur: NoteEntryState = getEntry(scope, key);
  if (!cur.loaded) {
    cur = await fetchNote(scope, key, qc);
  }
  if (cur.meta?.feishu?.doc_token) {
    const res = await runAppendExcerptOp(scope, key, opts, qc);
    return {
      ok: res.ok,
      mode: res.ok ? 'feishu' : 'failed',
      ...(res.timeout ? { timeout: true } : {}),
      message: res.message,
    };
  }
  addStashedExcerpt(scope, key, {
    excerpt: opts.excerpt.trim(),
    sourceTopicKey: opts.sourceTopicKey,
    sourceSeq: opts.sourceSeq,
    heading: opts.heading,
  });
  return {
    ok: true,
    mode: 'stashed',
    message: '已暂存摘录，创建或关联飞书文档后将自动带入',
  };
}

/* ---------- 内部驱动注入（供单测在无浏览器/无网络环境中验证状态机） ---------- */

export function configureNoteRuntimeForTest(opts: {
  runner?: NoteOpRunner;
  legacyIdb?: LegacyDraftIdbAdapter;
  site?: string;
  who?: string;
  tenantHost?: string | null;
}): void {
  if (opts.runner) noteOpRunner = opts.runner;
  if (opts.legacyIdb) legacyIdb = opts.legacyIdb;
  if (opts.site !== undefined || opts.who !== undefined) {
    explicitScopeTag = hash(`${opts.site ?? ''}\u0000${opts.who ?? ''}`);
    setNoteDocCacheScope(explicitScopeTag);
  }
  if (opts.tenantHost !== undefined) {
    setNoteTenantHost(opts.tenantHost);
  }
}

export function resetNoteStoreForTest(): void {
  scopeGeneration += 1;
  clearRuntimeMaps();
  clearNoteDocCache();
  explicitScopeTag = null;
  noteOpRunner = defaultNoteOpRunner;
  legacyIdb = defaultLegacyIdb;
  useNoteStore.setState({
    globalOpen: false,
    followMode: 'auto',
    activeTarget: null,
    widthPreset: 'default',
    mobileOpenById: {},
    scopeByTopic: {},
    viewModeById: {},
    stashedById: {},
    legacyDraftById: {},
    tenantHost: null,
    entries: {},
  });
}
