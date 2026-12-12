/**
 * 外部模块级 LRU 文档缓存（对抗 KeepAlivePool dynamicKeep.max = 6 淘汰）：
 * - 笔记精读正文与评论（上限 12 篇），切签被卸载后再切回零重复拉取；
 * - 已拉取产物文本/元信息与分片（上限 16 份），切签或切换开头/末尾分片零重复拉取；
 * - 按站点与登录身份前缀隔离，换账号或退出登录时同步清空，互不串台；
 * - 记录阅读滚动位置，切签返回后保持原读处。
 */
import { useSyncExternalStore } from 'react';
import type {
  ArtifactFetchResult,
  ArtifactFetchText,
  NoteDocComments,
  NoteDocView,
  NoteScope,
} from '@shared/api.interface';
import { Lru } from '@client/src/lib/lru';
import { artifactDocKey } from './docRoute';

export const NOTE_DOC_LRU_MAX = 12;
export const ARTIFACT_DOC_LRU_MAX = 16;
const ARTIFACT_META_MAX = 256;

export interface CachedNoteDoc {
  scope: NoteScope;
  targetKey: string;
  docToken: string;
  view?: NoteDocView;
  comments?: NoteDocComments;
  viewFetchedAt?: number;
  commentsFetchedAt?: number;
  /** 追加摘录或编辑后标记精读缓存需按需刷新（保留旧正文先秒出，点刷新或切回时可重拉） */
  viewStale?: boolean;
  scrollTop?: number;
}

export interface ArtifactMeta {
  name?: string;
  ext?: string;
  link?: string;
  size?: number;
}

export type ArtifactTextSlice = 'full' | 'head' | 'tail';

export interface CachedArtifactDoc {
  topicKey: string;
  jobId: string;
  artifactKey: string;
  name?: string;
  ext?: string;
  link?: string;
  knownSize?: number;
  result?: ArtifactFetchResult;
  slices?: Partial<Record<ArtifactTextSlice, ArtifactFetchText>>;
  activeSlice?: ArtifactTextSlice;
  fetchedAt?: number;
  scrollTop?: number;
}

const noteDocLru = new Lru<string, CachedNoteDoc>(NOTE_DOC_LRU_MAX);
const artifactDocLru = new Lru<string, CachedArtifactDoc>(ARTIFACT_DOC_LRU_MAX);
const artifactMetaLru = new Lru<string, ArtifactMeta>(ARTIFACT_META_MAX);
const listeners = new Set<() => void>();
const clearListeners = new Set<() => void>();
let scopePrefix = 'default';
let scopeGeneration = 0;
let cacheVersion = 0;

function emit(): void {
  cacheVersion += 1;
  listeners.forEach((fn: () => void) => fn());
}

function emitCleared(): void {
  clearListeners.forEach((fn: () => void) => fn());
}

export function subscribeDocCache(cb: () => void): () => void {
  listeners.add(cb);
  return () => listeners.delete(cb);
}

/** 订阅缓存因切账号或退出登录而整表清空的事件（供 artifactStore 同步清在途状态） */
export function subscribeDocCacheClear(cb: () => void): () => void {
  clearListeners.add(cb);
  return () => clearListeners.delete(cb);
}

export function getNoteDocCacheScope(): string {
  return scopePrefix;
}

/** 真实切换账号或显式清空缓存时才递增（首次 default -> 真实作用域迁移不递增，防冷刷新在途请求被误丢弃） */
export function getNoteDocCacheGeneration(): number {
  return scopeGeneration;
}

export function useDocCacheVersion(): number {
  return useSyncExternalStore(subscribeDocCache, () => cacheVersion, () => 0);
}

export function noteDocCacheKey(scope: NoteScope, targetKey: string, docToken: string): string {
  return `${scopePrefix}:${scope}:${targetKey}:${docToken}`;
}

export function artifactDocCacheKey(topicKey: string, jobId: string, artifactKey: string): string {
  return `${scopePrefix}:artifact:${topicKey}:${jobId}:${artifactKey}`;
}

function artifactMetaCacheKey(docKey: string): string {
  return `${scopePrefix}:${docKey}`;
}

function migrateLruScope<T>(lru: Lru<string, T>, fromPrefix: string, toPrefix: string): void {
  const oldLead = `${fromPrefix}:`;
  const snapshot: [string, T][] = [...lru.entries()];
  if (!snapshot.length) return;
  lru.clear();
  for (const [k, v] of snapshot) {
    const suffix: string = k.startsWith(oldLead) ? k.slice(oldLead.length) : k;
    lru.set(`${toPrefix}:${suffix}`, v);
  }
}

export function setNoteDocCacheScope(prefix: string): void {
  const clean: string = prefix || 'default';
  if (scopePrefix === clean) return;
  const prev: string = scopePrefix;
  scopePrefix = clean;
  // 冷刷新首次从 default 确定真实账号作用域时不清空已登记的名字与缓存（身份不一致时 use-snapshot-cache 会整页刷新）
  if (prev === 'default' && clean !== 'default') {
    migrateLruScope(noteDocLru, prev, clean);
    migrateLruScope(artifactDocLru, prev, clean);
    migrateLruScope(artifactMetaLru, prev, clean);
    emit();
    return;
  }
  noteDocLru.clear();
  artifactDocLru.clear();
  artifactMetaLru.clear();
  scopeGeneration += 1;
  emitCleared();
  emit();
}

export function clearNoteDocCache(): void {
  const hadData: boolean = noteDocLru.size > 0 || artifactDocLru.size > 0 || artifactMetaLru.size > 0;
  noteDocLru.clear();
  artifactDocLru.clear();
  artifactMetaLru.clear();
  scopeGeneration += 1;
  emitCleared();
  if (hadData) emit();
}

export function getCachedNoteDoc(scope: NoteScope, targetKey: string, docToken: string): CachedNoteDoc | undefined {
  if (!targetKey || !docToken) return undefined;
  return noteDocLru.get(noteDocCacheKey(scope, targetKey, docToken));
}

export function setCachedNoteDocView(
  scope: NoteScope,
  targetKey: string,
  docToken: string,
  view: NoteDocView,
): CachedNoteDoc {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  const next: CachedNoteDoc = {
    ...(prev ?? { scope, targetKey, docToken }),
    view,
    viewFetchedAt: Date.now(),
    viewStale: false,
  };
  noteDocLru.set(k, next);
  emit();
  return next;
}

export function setCachedNoteDocComments(
  scope: NoteScope,
  targetKey: string,
  docToken: string,
  comments: NoteDocComments,
): CachedNoteDoc {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  const next: CachedNoteDoc = {
    ...(prev ?? { scope, targetKey, docToken }),
    comments,
    commentsFetchedAt: Date.now(),
  };
  noteDocLru.set(k, next);
  emit();
  return next;
}

export function markNoteDocViewStale(scope: NoteScope, targetKey: string, docToken: string): void {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  if (!prev || prev.viewStale) return;
  noteDocLru.set(k, { ...prev, viewStale: true });
  emit();
}

export function setCachedNoteDocScroll(scope: NoteScope, targetKey: string, docToken: string, scrollTop: number): void {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  if (!prev) return;
  // 滚动位置高频更新不触发全局订阅重渲染，直接原地更新
  prev.scrollTop = Math.max(0, Math.round(scrollTop));
}

export function getNoteDocCacheSize(): number {
  return noteDocLru.size;
}

export function useCachedNoteDoc(
  scope: NoteScope,
  targetKey: string,
  docToken: string | undefined,
): CachedNoteDoc | undefined {
  return useSyncExternalStore(
    subscribeDocCache,
    () => (targetKey && docToken ? noteDocLru.get(noteDocCacheKey(scope, targetKey, docToken)) : undefined),
    () => undefined,
  );
}

/* ---------- 产物 16 份 LRU 缓存与轻量展示元信息 ---------- */

function mergeArtifactMeta(docKey: string, patch: ArtifactMeta): void {
  if (!docKey) return;
  const mk: string = artifactMetaCacheKey(docKey);
  const prev: ArtifactMeta | undefined = artifactMetaLru.get(mk);
  const next: ArtifactMeta = {
    ...(prev ?? {}),
    ...(patch.name ? { name: patch.name } : {}),
    ...(patch.ext !== undefined ? { ext: patch.ext } : {}),
    ...(patch.link ? { link: patch.link } : {}),
    ...(patch.size !== undefined ? { size: patch.size } : {}),
  };
  if (
    prev
    && prev.name === next.name
    && prev.ext === next.ext
    && prev.link === next.link
    && prev.size === next.size
  ) {
    return;
  }
  artifactMetaLru.set(mk, next);
  emit();
}

/** 点击产物行或读到轮次列表时预登记文件名与飞书链接，使顶签栏与分屏窗格头立即可见真实文件名 */
export function registerArtifactMeta(
  topicKey: string,
  jobId: string,
  artifactKey: string,
  meta: ArtifactMeta,
): void {
  if (!topicKey || !jobId || !artifactKey) return;
  mergeArtifactMeta(artifactDocKey(topicKey, jobId, artifactKey), meta);
}

export function getArtifactMeta(docKey: string): ArtifactMeta | undefined {
  if (!docKey) return undefined;
  return artifactMetaLru.get(artifactMetaCacheKey(docKey));
}

export function useArtifactMeta(docKey: string | undefined): ArtifactMeta | undefined {
  return useSyncExternalStore(
    subscribeDocCache,
    () => (docKey ? artifactMetaLru.get(artifactMetaCacheKey(docKey)) : undefined),
    () => undefined,
  );
}

export function getCachedArtifactDoc(
  topicKey: string,
  jobId: string,
  artifactKey: string,
): CachedArtifactDoc | undefined {
  if (!topicKey || !jobId || !artifactKey) return undefined;
  return artifactDocLru.get(artifactDocCacheKey(topicKey, jobId, artifactKey));
}

export function setCachedArtifactResult(
  topicKey: string,
  jobId: string,
  artifactKey: string,
  result: ArtifactFetchResult,
  opts?: { link?: string; resetSlices?: boolean },
): CachedArtifactDoc {
  const k: string = artifactDocCacheKey(topicKey, jobId, artifactKey);
  const prev: CachedArtifactDoc | undefined = artifactDocLru.get(k);
  const nextSlices: Partial<Record<ArtifactTextSlice, ArtifactFetchText>> = opts?.resetSlices
    ? {}
    : { ...(prev?.slices ?? {}) };
  let activeSlice: ArtifactTextSlice | undefined = opts?.resetSlices ? undefined : prev?.activeSlice;

  if (result.kind === 'text') {
    nextSlices[result.slice] = result;
    activeSlice = result.slice;
  }

  const next: CachedArtifactDoc = {
    ...(prev ?? { topicKey, jobId, artifactKey }),
    ...(result.name ? { name: result.name } : {}),
    ...(result.ext !== undefined ? { ext: result.ext } : {}),
    ...(opts?.link ? { link: opts.link } : {}),
    ...(result.size !== undefined ? { knownSize: result.size } : {}),
    result,
    slices: nextSlices,
    activeSlice,
    fetchedAt: Date.now(),
  };
  artifactDocLru.set(k, next);
  mergeArtifactMeta(artifactDocKey(topicKey, jobId, artifactKey), {
    name: next.name,
    ext: next.ext,
    link: next.link,
    size: next.knownSize,
  });
  emit();
  return next;
}

/** 在已缓存的 head / tail 文本分片间瞬时切换 */
export function setCachedArtifactActiveSlice(
  topicKey: string,
  jobId: string,
  artifactKey: string,
  slice: ArtifactTextSlice,
): CachedArtifactDoc | undefined {
  const k: string = artifactDocCacheKey(topicKey, jobId, artifactKey);
  const prev: CachedArtifactDoc | undefined = artifactDocLru.get(k);
  const target: ArtifactFetchText | undefined = prev?.slices?.[slice];
  if (!prev || !target) return undefined;
  const next: CachedArtifactDoc = {
    ...prev,
    result: target,
    activeSlice: slice,
  };
  artifactDocLru.set(k, next);
  emit();
  return next;
}

export function setCachedArtifactScroll(
  topicKey: string,
  jobId: string,
  artifactKey: string,
  scrollTop: number,
): void {
  const k: string = artifactDocCacheKey(topicKey, jobId, artifactKey);
  const prev: CachedArtifactDoc | undefined = artifactDocLru.get(k);
  if (!prev) return;
  prev.scrollTop = Math.max(0, Math.round(scrollTop));
}

export function getArtifactDocCacheSize(): number {
  return artifactDocLru.size;
}

export function useCachedArtifactDoc(
  topicKey: string,
  jobId: string,
  artifactKey: string,
): CachedArtifactDoc | undefined {
  return useSyncExternalStore(
    subscribeDocCache,
    () => (topicKey && jobId && artifactKey ? artifactDocLru.get(artifactDocCacheKey(topicKey, jobId, artifactKey)) : undefined),
    () => undefined,
  );
}
