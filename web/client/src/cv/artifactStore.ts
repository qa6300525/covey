/**
 * 产物按需拉取通道、在途去重、请求序号防乱序覆盖与统一打开导航：
 * - 统一经 sendOp('artifact_fetch') 拉取，套硬 15 秒超时并透传 gone 在离页时立刻停轮询；
 * - 优先命中 docCache 16 份 LRU 与文本分片缓存，强制刷新清空同条目旧分片；
 * - mode='download' 每次直发请求不进长期缓存，下载 Blob 强制 application/octet-stream；
 * - 统一封装「单击开顶部虚线临时预览签（先转正来源话题签）」与「◫ / Alt+点击 右侧分屏」打开动作，供 AnswerFoot、TopicOverview 与快切条共用。
 */
import { useSyncExternalStore } from 'react';
import type { NavigateFunction } from 'react-router-dom';
import type { QueryClient } from '@tanstack/react-query';
import type {
  ArtifactFetchFile,
  ArtifactFetchMode,
  ArtifactFetchPayload,
  ArtifactFetchResult,
  ArtifactItem,
  OutboxRequest,
} from '@shared/api.interface';
import { downloadUploadFile } from '@client/src/api/workbench';
import {
  ARTIFACT_FETCH_WAIT_MS,
  asArtifactFetchResult,
  type ArtifactErrorKind,
} from './artifactModel';
import {
  getCachedArtifactDoc,
  getNoteDocCacheGeneration,
  registerArtifactMeta,
  setCachedArtifactActiveSlice,
  setCachedArtifactResult,
  subscribeDocCacheClear,
  type CachedArtifactDoc,
} from './docCache';
import { artifactDocKey, artifactDocPath, artifactRefKey, parseArtifactRef } from './docRoute';
import { sendOp, type OpResult } from './sendOp';
import {
  focusedPaneOf,
  markPendingPreview,
  MIN_SPLIT_VIEWPORT_W,
  openTargetBeside,
  openTargetInGroup,
  openWorkTabPermanent,
  paneTargetPath,
  promoteWorkTab,
  setWorkTabTitle,
  type PaneTarget,
} from './splitLayout';

export interface ArtifactRuntimeState {
  loading: boolean;
  sliceLoading: boolean;
  downloading: boolean;
  errorKind: ArtifactErrorKind | null;
  errorMessage: string;
}

const IDLE_RUNTIME: ArtifactRuntimeState = {
  loading: false,
  sliceLoading: false,
  downloading: false,
  errorKind: null,
  errorMessage: '',
};

const runtimeMap = new Map<string, ArtifactRuntimeState>();
const inFlight = new Map<string, Promise<FetchArtifactOutcome>>();
const viewSeqMap = new Map<string, number>();
const downloadSeqMap = new Map<string, number>();
const runtimeListeners = new Set<() => void>();

function emitRuntime(): void {
  runtimeListeners.forEach((fn: () => void) => fn());
}

// 切账号或清缓存时同步清空运行时状态与在途去重，并令所有在途请求序号失效
subscribeDocCacheClear(() => {
  runtimeMap.clear();
  inFlight.clear();
  viewSeqMap.clear();
  downloadSeqMap.clear();
  emitRuntime();
});

function runtimeKey(topicKey: string, jobId: string, artifactKey: string): string {
  return `${topicKey}\u0000${jobId}\u0000${artifactKey}`;
}

function patchRuntime(key: string, patch: Partial<ArtifactRuntimeState>): void {
  const prev: ArtifactRuntimeState = runtimeMap.get(key) ?? IDLE_RUNTIME;
  const next: ArtifactRuntimeState = { ...prev, ...patch };
  if (
    prev.loading === next.loading
    && prev.sliceLoading === next.sliceLoading
    && prev.downloading === next.downloading
    && prev.errorKind === next.errorKind
    && prev.errorMessage === next.errorMessage
  ) {
    return;
  }
  runtimeMap.set(key, next);
  emitRuntime();
}

export function setArtifactDownloading(
  topicKey: string,
  jobId: string,
  artifactKey: string,
  downloading: boolean,
): void {
  patchRuntime(runtimeKey(topicKey, jobId, artifactKey), { downloading });
}

export function useArtifactRuntime(
  topicKey: string,
  jobId: string,
  artifactKey: string,
): ArtifactRuntimeState {
  const key: string = runtimeKey(topicKey, jobId, artifactKey);
  return useSyncExternalStore(
    (cb: () => void) => {
      runtimeListeners.add(cb);
      return () => runtimeListeners.delete(cb);
    },
    () => runtimeMap.get(key) ?? IDLE_RUNTIME,
    () => IDLE_RUNTIME,
  );
}

function makeArtifactOpId(): string {
  const c = typeof globalThis !== 'undefined' ? (globalThis as { crypto?: { randomUUID?: () => string } }).crypto : undefined;
  if (c?.randomUUID) return `art-${c.randomUUID()}`;
  return `art-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export interface FetchArtifactOutcome {
  ok: boolean;
  fromCache?: boolean;
  aborted?: boolean;
  result?: ArtifactFetchResult;
  errorKind?: ArtifactErrorKind;
  message?: string;
}

/** 构造严格符合服务端校验白名单的 artifact_fetch 请求体（key 与 name 二选一） */
export function buildArtifactFetchPayload(
  jobId: string,
  artifactKey: string,
  mode: ArtifactFetchMode = 'preview',
): ArtifactFetchPayload | null {
  const ref = parseArtifactRef(artifactKey);
  if (!ref || !jobId) return null;
  const payload: ArtifactFetchPayload = ref.by === 'key'
    ? { job_id: jobId, key: ref.key }
    : { job_id: jobId, name: ref.name };
  if (mode !== 'preview') payload.mode = mode;
  return payload;
}

export async function fetchArtifact(opts: {
  topicKey: string;
  jobId: string;
  artifactKey: string;
  mode?: ArtifactFetchMode;
  qc: QueryClient;
  force?: boolean;
  link?: string;
  gone?: () => boolean;
}): Promise<FetchArtifactOutcome> {
  const mode: ArtifactFetchMode = opts.mode ?? 'preview';
  const isDownload: boolean = mode === 'download';
  const rKey: string = runtimeKey(opts.topicKey, opts.jobId, opts.artifactKey);
  const cached: CachedArtifactDoc | undefined = getCachedArtifactDoc(opts.topicKey, opts.jobId, opts.artifactKey);

  // 1. 命中模块级 16 份 LRU 缓存时直接返回，切签或切分片零重复拉取；download 每次直发不走长期缓存
  if (!opts.force && !isDownload && cached) {
    if (mode === 'preview' && cached.result && cached.result.kind !== 'fallback') {
      patchRuntime(rKey, { loading: false, errorKind: null, errorMessage: '' });
      return { ok: true, fromCache: true, result: cached.result };
    }
    if ((mode === 'head' || mode === 'tail') && cached.slices?.[mode]) {
      const updated = setCachedArtifactActiveSlice(opts.topicKey, opts.jobId, opts.artifactKey, mode);
      patchRuntime(rKey, { sliceLoading: false, errorKind: null, errorMessage: '' });
      return { ok: true, fromCache: true, result: updated?.result ?? cached.slices[mode] };
    }
  }

  // 2. 浏览器离线态立即短路给出明确原因，不挂起 15 秒
  if (typeof navigator !== 'undefined' && navigator.onLine === false) {
    if (!isDownload) {
      patchRuntime(rKey, { loading: false, sliceLoading: false, errorKind: 'offline', errorMessage: '' });
    }
    return { ok: false, errorKind: 'offline', message: '当前网络已断开，无法从开发机拉取产物' };
  }

  const payload: ArtifactFetchPayload | null = buildArtifactFetchPayload(opts.jobId, opts.artifactKey, mode);
  if (!payload) {
    if (!isDownload) {
      patchRuntime(rKey, { loading: false, sliceLoading: false, errorKind: 'not_found', errorMessage: '产物地址参数不完整' });
    }
    return { ok: false, errorKind: 'not_found', message: '产物地址参数不完整' };
  }

  const flightKey = `${rKey}\u0000${mode}`;
  const existing = inFlight.get(flightKey);
  if (existing && !opts.force && !opts.gone?.()) return existing;

  const seqMap = isDownload ? downloadSeqMap : viewSeqMap;
  const seq: number = (seqMap.get(rKey) ?? 0) + 1;
  seqMap.set(rKey, seq);
  const reqGen: number = getNoteDocCacheGeneration();
  const isCurrent = (): boolean => seqMap.get(rKey) === seq && getNoteDocCacheGeneration() === reqGen;

  const task: Promise<FetchArtifactOutcome> = (async (): Promise<FetchArtifactOutcome> => {
    if (isDownload) {
      patchRuntime(rKey, { downloading: true });
    } else if (mode === 'head' || mode === 'tail') {
      patchRuntime(rKey, { sliceLoading: true });
    } else {
      patchRuntime(rKey, { loading: true, errorKind: null, errorMessage: '' });
    }

    let timedOut = false;
    let hardTimer: ReturnType<typeof setTimeout> | null = null;
    try {
      const req: OutboxRequest = {
        op_id: makeArtifactOpId(),
        kind: 'artifact_fetch',
        topic_key: opts.topicKey,
        payload: { ...payload },
      };
      const effGone = (): boolean => timedOut || Boolean(opts.gone?.()) || !isCurrent();

      const hardTimeout = new Promise<OpResult>((resolve) => {
        hardTimer = setTimeout(() => {
          timedOut = true;
          resolve({ phase: 'timeout', message: '' });
        }, ARTIFACT_FETCH_WAIT_MS);
      });

      const res: OpResult = await Promise.race([
        sendOp(req, opts.qc, undefined, effGone, ARTIFACT_FETCH_WAIT_MS),
        hardTimeout,
      ]);

      // 已被更新的刷新/切片请求取代或已切换账号作用域：静默丢弃旧响应，绝不覆盖新状态
      if (!isCurrent()) {
        return { ok: false, aborted: true };
      }

      // 调用方离页/卸载主动中止轮询：不写入假 timeout 错误态，下次切回仍可重新正常拉取
      if (opts.gone?.() && !timedOut && res.phase === 'timeout') {
        return { ok: false, aborted: true };
      }

      if (res.phase === 'timeout') {
        if (!isDownload) {
          patchRuntime(rKey, { errorKind: 'timeout', errorMessage: '' });
        }
        return { ok: false, errorKind: 'timeout', message: '拉取超过 15 秒无响应，开发机可能暂时离线或正忙' };
      }

      if (res.phase === 'unsent') {
        const isClientReject: boolean = typeof res.status === 'number' && res.status >= 400 && res.status < 500;
        const errKind: ArtifactErrorKind = isClientReject ? 'failed' : 'offline';
        const errMsg: string = res.message || (isClientReject ? '服务端拒绝了该读取请求' : '连不上网页服务，请检查网络后重试');
        if (!isDownload) {
          patchRuntime(rKey, { errorKind: errKind, errorMessage: res.message || '' });
        }
        return { ok: false, errorKind: errKind, message: errMsg };
      }

      if (res.phase !== 'done') {
        if (!isDownload) {
          patchRuntime(rKey, { errorKind: 'failed', errorMessage: res.message || '' });
        }
        return { ok: false, errorKind: 'failed', message: res.message || '未能拉取该产物，请稍后重试' };
      }

      const parsed: ArtifactFetchResult | undefined = asArtifactFetchResult(res.data);
      if (!parsed) {
        if (!isDownload) {
          patchRuntime(rKey, { errorKind: 'failed', errorMessage: '回执缺少产物内容，请重试' });
        }
        return { ok: false, errorKind: 'failed', message: '回执缺少产物内容，请重试' };
      }

      if (isDownload) {
        if (parsed.kind === 'fallback') {
          return { ok: false, errorKind: parsed.reason, message: parsed.message || '该文件无法下载' };
        }
        return { ok: true, result: parsed };
      }

      setCachedArtifactResult(opts.topicKey, opts.jobId, opts.artifactKey, parsed, {
        link: opts.link,
        resetSlices: Boolean(opts.force),
      });
      if (parsed.name) {
        setWorkTabTitle({ type: 'doc', key: artifactDocKey(opts.topicKey, opts.jobId, opts.artifactKey) }, parsed.name);
      }
      patchRuntime(rKey, { errorKind: null, errorMessage: '' });
      return { ok: true, result: parsed };
    } finally {
      if (hardTimer !== null) clearTimeout(hardTimer);
      if (isCurrent()) {
        if (isDownload) {
          patchRuntime(rKey, { downloading: false });
        } else if (mode === 'head' || mode === 'tail') {
          patchRuntime(rKey, { sliceLoading: false });
        } else {
          patchRuntime(rKey, { loading: false });
        }
      }
    }
  })();

  inFlight.set(flightKey, task);
  try {
    return await task;
  } finally {
    if (inFlight.get(flightKey) === task) inFlight.delete(flightKey);
  }
}

/** 通过受鉴权 /api/uploads/:id/download 拉取 Blob，强制 octet-stream 后触发浏览器保存文件 */
export async function saveUploadedArtifact(file: Pick<ArtifactFetchFile, 'file_id' | 'name'>): Promise<{ ok: boolean; message?: string }> {
  try {
    const blob: Blob = await downloadUploadFile(file.file_id);
    const safeBlob = new Blob([blob], { type: 'application/octet-stream' });
    const url: string = URL.createObjectURL(safeBlob);
    const a: HTMLAnchorElement = document.createElement('a');
    a.href = url;
    a.download = file.name || 'artifact';
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    return { ok: true };
  } catch {
    return { ok: false, message: '下载文件失败，请稍后重试或去飞书云空间打开' };
  }
}

/* ---------- 统一产物导航入口（顶部临时预览签 / 右侧分屏对照） ---------- */

/** 单击产物行：桌面端先转正来源话题临时签，再在当前聚焦分组以虚线临时预览签打开（连点多份原地复用；别的分组的预览签不受影响），手机端直达产物阅读页 */
export function openArtifactPreview(opts: {
  topicKey: string;
  jobId: string;
  item: Pick<ArtifactItem, 'name' | 'key' | 'link' | 'size'>;
  desktop: boolean;
  viewportWidth?: number;
  navigate: NavigateFunction;
}): string | null {
  const refKey: string = artifactRefKey(opts.item);
  if (!opts.topicKey || !opts.jobId || !refKey) return null;
  const docKey: string = artifactDocKey(opts.topicKey, opts.jobId, refKey);
  const path: string = artifactDocPath(opts.topicKey, opts.jobId, refKey);
  registerArtifactMeta(opts.topicKey, opts.jobId, refKey, {
    name: opts.item.name,
    link: opts.item.link,
    size: opts.item.size,
  });
  if (opts.desktop) {
    // 键盘回车等无指针交互从来源话题临时签打开产物时，先把来源话题签转正，避免来源话题签被替换掉
    promoteWorkTab({ type: 'topic', key: opts.topicKey });
    markPendingPreview({ type: 'doc', key: docKey, title: opts.item.name });
  }
  void opts.navigate(path);
  return path;
}

/** 点击 ◫ 或 Alt+点击：以常驻文档签在右侧分屏打开，边聊边对照 */
export function openArtifactInSplit(opts: {
  topicKey: string;
  jobId: string;
  item: Pick<ArtifactItem, 'name' | 'key' | 'link' | 'size'>;
  desktop: boolean;
  viewportWidth?: number;
  navigate: NavigateFunction;
}): string | null {
  const refKey: string = artifactRefKey(opts.item);
  if (!opts.topicKey || !opts.jobId || !refKey) return null;
  const docKey: string = artifactDocKey(opts.topicKey, opts.jobId, refKey);
  const path: string = artifactDocPath(opts.topicKey, opts.jobId, refKey);
  registerArtifactMeta(opts.topicKey, opts.jobId, refKey, {
    name: opts.item.name,
    link: opts.item.link,
    size: opts.item.size,
  });
  if (!opts.desktop) {
    void opts.navigate(path);
    return path;
  }
  const target: PaneTarget = { kind: 'doc', key: docKey };
  openWorkTabPermanent({ type: 'doc', key: docKey, title: opts.item.name });
  const vw: number = opts.viewportWidth ?? (typeof window !== 'undefined' ? window.innerWidth : 1440);
  if (vw > 0 && vw < MIN_SPLIT_VIEWPORT_W) {
    const res = openTargetInGroup(target);
    void opts.navigate(paneTargetPath(focusedPaneOf(res.state).target));
    return path;
  }
  const next = openTargetBeside(target);
  void opts.navigate(paneTargetPath(focusedPaneOf(next).target));
  return path;
}

/** 在全幅产物签内一键与所属话题左右分屏（左原话题、右当前产物） */
export function openArtifactBesideTopic(opts: {
  topicKey: string;
  jobId: string;
  artifactKey: string;
  title?: string;
  viewportWidth?: number;
  navigate: NavigateFunction;
}): void {
  const docKey: string = artifactDocKey(opts.topicKey, opts.jobId, opts.artifactKey);
  const vw: number = opts.viewportWidth ?? (typeof window !== 'undefined' ? window.innerWidth : 1440);
  if (vw > 0 && vw < MIN_SPLIT_VIEWPORT_W) return;
  openWorkTabPermanent({ type: 'topic', key: opts.topicKey });
  openWorkTabPermanent({ type: 'doc', key: docKey, ...(opts.title ? { title: opts.title } : {}) });
  openTargetInGroup({ kind: 'topic', key: opts.topicKey });
  const next = openTargetBeside({ kind: 'doc', key: docKey });
  void opts.navigate(paneTargetPath(focusedPaneOf(next).target));
}
