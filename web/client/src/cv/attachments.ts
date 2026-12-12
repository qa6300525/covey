import { useSyncExternalStore } from 'react';
import { UPLOAD_MAX_BYTES, UPLOAD_MAX_FILES, type SayFile } from '@shared/api.interface';
import { peerUrlForTopic } from '@client/src/api/peer';
import { uploadDone, uploadPart, uploadStart } from '@client/src/api/workbench';
import {
  MAX_UPLOAD_CONCURRENCY,
  applyRestoreDraftAttachments,
  createUploadQueue,
  isAbortError,
  isRetryableUploadError,
  partBytesOf,
  partRange,
  sleepWithSignal,
  stripThumbsForStorage,
  uploadRetryDelayMs,
  type RestoreAttachmentsInput,
  type RestoreAttachmentsResult,
} from './uploadParts';
import { errorText } from './format';

export type { RestoreAttachmentsResult };

/** 输入框的一个附件：选好就开始传，传完才有 file（发送时带的编号） */
export interface Attachment {
  key: string;
  name: string;
  mime: string;
  size: number;
  image: boolean;
  /** 图片的本地预览小图（仅存内存，不写进 localStorage 以免挤爆配额） */
  thumb?: string;
  /** 加进来的时刻（毫秒）：网页库里的附件 7 天过期，存着的草稿附件 6 天后不再拿出来 */
  at?: number;
  phase: 'uploading' | 'done' | 'failed';
  /** 0–1 */
  progress: number;
  error?: string;
  file?: SayFile;
  /** 复用历史轮次已同步图片的 id（发送时写入 SayPayload.reuse_images，免重传） */
  reuseId?: string;
}

const RETRIES = 2;

function base64Of(blob: Blob): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => {
      const s: string = String(r.result ?? '');
      resolve(s.slice(s.indexOf(',') + 1));
    };
    r.onerror = () => reject(r.error ?? new Error('读不了这个文件'));
    r.readAsDataURL(blob);
  });
}

async function withRetry<T>(fn: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  let last: unknown;
  for (let i = 0; i <= RETRIES; i += 1) {
    if (signal?.aborted) {
      const err = new Error('上传已取消');
      err.name = 'AbortError';
      throw err;
    }
    try {
      return await fn();
    } catch (e) {
      last = e;
      if (signal?.aborted || !isRetryableUploadError(e) || i === RETRIES) throw e;
      await sleepWithSignal(uploadRetryDelayMs(e, i), signal);
    }
  }
  throw last;
}

/** 粘贴的截图没有名字（image.png），加上时刻免得几张同名 */
function nameOf(f: File): string {
  if (f.name && f.name !== 'image.png') return f.name;
  const d = new Date();
  const p = (n: number): string => String(n).padStart(2, '0');
  return `截图-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}.${(f.type.split('/')[1] || 'png').replace('jpeg', 'jpg')}`;
}

/* 草稿附件按对话分开存：模块里保留一份，切换对话、组件卸载都不停传也不丢；
 * 写进 localStorage 时仅保存已完成附件的轻量元数据，剥掉 base64 缩略图以免挤爆配额。 */
const STORE_PREFIX = 'covey.atts.';
const KEEP_MS = 6 * 86400000;
const THUMB_PX = 240;
const EMPTY: Attachment[] = [];
const lists = new Map<string, Attachment[]>();
const blobs = new Map<string, File>(); // 附件 key -> 原文件（看大图、重传用；刷新后就没有了）
const controllers = new Map<string, AbortController>();
const uploadQueue = createUploadQueue(MAX_UPLOAD_CONCURRENCY);
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());
let sweptExpired = false;

function sweepExpiredDrafts(): void {
  if (sweptExpired || typeof window === 'undefined') return;
  sweptExpired = true;
  try {
    const now = Date.now();
    const toRemove: string[] = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {
      const k = window.localStorage.key(i);
      if (!k || !k.startsWith(STORE_PREFIX)) continue;
      const raw = window.localStorage.getItem(k);
      if (!raw) {
        toRemove.push(k);
        continue;
      }
      try {
        const parsed: unknown = JSON.parse(raw);
        if (!Array.isArray(parsed)) {
          toRemove.push(k);
          continue;
        }
        const alive = (parsed as Attachment[]).filter((a) => a.phase === 'done' && (a.file || a.reuseId) && now - (a.at ?? 0) < KEEP_MS);
        if (!alive.length) {
          toRemove.push(k);
        } else if (alive.some((a) => Boolean(a.thumb)) || alive.length !== parsed.length) {
          // 顺手清掉旧版写入的缩略图和过期条目，释放存储空间
          window.localStorage.setItem(k, JSON.stringify(stripThumbsForStorage(alive)));
        }
      } catch {
        toRemove.push(k);
      }
    }
    for (const k of toRemove) window.localStorage.removeItem(k);
  } catch {
    // 忽略受限环境存储异常
  }
}

function loadList(conv: string): Attachment[] {
  sweepExpiredDrafts();
  try {
    const raw: string | null = window.localStorage.getItem(STORE_PREFIX + conv);
    const v: unknown = raw ? JSON.parse(raw) : [];
    return (Array.isArray(v) ? (v as Attachment[]) : []).filter((a: Attachment) => a.phase === 'done' && (a.file || a.reuseId) && Date.now() - (a.at ?? 0) < KEEP_MS);
  } catch {
    return [];
  }
}
function saveList(conv: string, items: Attachment[]): void {
  try {
    const kept = stripThumbsForStorage(items);
    if (kept.length) window.localStorage.setItem(STORE_PREFIX + conv, JSON.stringify(kept));
    else window.localStorage.removeItem(STORE_PREFIX + conv);
  } catch {
    /* 存储受限时只在内存里保留 */
  }
}
export function getAttachments(conv: string): Attachment[] {
  if (!lists.has(conv)) lists.set(conv, loadList(conv));
  return lists.get(conv) ?? EMPTY;
}
function setList(conv: string, f: (cur: Attachment[]) => Attachment[]): void {
  const next: Attachment[] = f(getAttachments(conv));
  lists.set(conv, next);
  saveList(conv, next);
  emit();
}
const patch = (conv: string, key: string, p: Partial<Attachment>): void =>
  setList(conv, (cur: Attachment[]) => cur.map((a: Attachment) => (a.key === key ? { ...a, ...p } : a)));

/** 发出去的图在本页的样子：上传编号 -> 原文件（这次打开页面以来传的）；地址按需建、最多留 LOCAL_KEPT 个 */
const LOCAL_KEPT = 40;
const sentById = new Map<string, File>();
const sizes = new WeakMap<File, [number, number]>();
const localUrls = new Map<string, string>();

/** 刚发出的一张图的本地地址和尺寸：服务端图传上来之前，气泡先用它，不用等。没有原文件时用内存里的草稿小图 */
export function localImage(id: string): { src: string; w?: number; h?: number } | undefined {
  const f: File | undefined = sentById.get(id);
  if (!f) {
    for (const list of lists.values()) {
      const a: Attachment | undefined = list.find((x: Attachment) => x.file?.id === id && x.thumb);
      if (a?.thumb) return { src: a.thumb };
    }
    return undefined;
  }
  let src: string | undefined = localUrls.get(id);
  if (src) {
    // 命中时刷新 LRU 位置，降低最近刚发图片被挤掉的概率
    localUrls.delete(id);
    localUrls.set(id, src);
  } else {
    src = URL.createObjectURL(f);
    localUrls.set(id, src);
    if (localUrls.size > LOCAL_KEPT) {
      const [oldId, oldUrl] = localUrls.entries().next().value as [string, string];
      localUrls.delete(oldId);
      sentById.delete(oldId);
      URL.revokeObjectURL(oldUrl);
    }
  }
  const wh: [number, number] | undefined = sizes.get(f);
  return wh ? { src, w: wh[0], h: wh[1] } : { src };
}

/** 图片缩成长边 THUMB_PX 的 JPEG data URL（仅内存预览）；读不了就 undefined */
function thumbOf(f: File): Promise<string | undefined> {
  return new Promise((resolve) => {
    const url: string = URL.createObjectURL(f);
    const img = new Image();
    img.onload = () => {
      if (img.naturalWidth && img.naturalHeight) sizes.set(f, [img.naturalWidth, img.naturalHeight]);
      const k: number = Math.min(1, THUMB_PX / Math.max(img.naturalWidth || 1, img.naturalHeight || 1));
      const c = document.createElement('canvas');
      c.width = Math.max(1, Math.round(img.naturalWidth * k));
      c.height = Math.max(1, Math.round(img.naturalHeight * k));
      c.getContext('2d')?.drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      try {
        resolve(c.toDataURL('image/jpeg', 0.8));
      } catch {
        resolve(undefined);
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(undefined);
    };
    img.src = url;
  });
}

function abortUpload(key: string): void {
  uploadQueue.cancel(key);
  const ctrl = controllers.get(key);
  if (ctrl) {
    controllers.delete(key);
    ctrl.abort();
  }
}

async function upload(conv: string, key: string, f: File, name: string): Promise<void> {
  abortUpload(key);
  const ctrl = new AbortController();
  controllers.set(key, ctrl);
  const { signal } = ctrl;
  patch(conv, key, { phase: 'uploading', progress: 0, error: undefined });

  await uploadQueue.enqueue(key, async () => {
    if (signal.aborted || !blobs.has(key)) return;
    try {
      const mime: string = f.type || 'application/octet-stream';
      const peerUrl = peerUrlForTopic(conv);
      const started = await withRetry(() => uploadStart({ name, mime, size: f.size }, signal, peerUrl), signal);
      if (signal.aborted || !blobs.has(key)) return;
      const { id, parts } = started;
      // 每段多大照服务端说的（按请求体上限放大，段数少了请求也少）；旧服务端不说，照 512 KiB
      const each: number = partBytesOf(started, f.size);
      for (let n = 0; n < parts; n += 1) {
        if (signal.aborted || !blobs.has(key)) return; // 删掉了
        const [from, to] = partRange(n, each, f.size);
        const data: string = await base64Of(f.slice(from, to));
        if (signal.aborted || !blobs.has(key)) return;
        await withRetry(() => uploadPart(id, { n, data }, signal, peerUrl), signal);
        if (signal.aborted || !blobs.has(key)) return;
        patch(conv, key, { progress: (n + 1) / parts });
      }
      if (signal.aborted || !blobs.has(key)) return;
      const file: SayFile = await withRetry(() => uploadDone(id, signal, peerUrl), signal);
      if (signal.aborted || !blobs.has(key)) return;
      if (mime.startsWith('image/')) sentById.set(file.id, f);
      patch(conv, key, { phase: 'done', progress: 1, file });
    } catch (e) {
      if (signal.aborted || isAbortError(e) || !blobs.has(key)) return;
      patch(conv, key, { phase: 'failed', error: errorText(e) });
    } finally {
      if (controllers.get(key) === ctrl) controllers.delete(key);
    }
  });
}

/** 附件的原文件（这次打开页面以来加的才有） */
export const blobOf = (key: string): File | undefined => blobs.get(key);

/**
 * 将撤回或失败气泡中的已上传文件与历史复用图片无损放回输入框草稿附件区：
 * - 已上传文件（带 id 与 size）直接恢复为已完成态，不重复上传；
 * - 历史轮次图片（reuseImages）挂为 reuseId 复用项，发送时经 SayPayload.reuse_images 透传；
 * - 仅按精确图片 id 映射本地缩略图（绝不按下标错配），超出附件上限的合法条目返回 skippedLimit 供界面显式提示。
 */
export function restoreDraftAttachments(
  conv: string,
  opts: RestoreAttachmentsInput,
): RestoreAttachmentsResult {
  let result: RestoreAttachmentsResult = { added: 0, skippedLimit: 0, skippedDuplicate: 0, skippedInvalid: 0 };
  setList(conv, (cur: Attachment[]) => {
    const merged = applyRestoreDraftAttachments(cur, opts, {
      maxFiles: UPLOAD_MAX_FILES,
      lookupLocalSrc: (id: string) => localImage(id)?.src,
      onFileRestored: (fid: string, key: string) => {
        const cached: File | undefined = sentById.get(fid);
        if (cached) blobs.set(key, cached);
      },
    });
    result = merged.result;
    return merged.items;
  });
  return result;
}

/** 从任意窗格或组件向指定对话（topicKey）的草稿附件区添加文件并启动分段上传（不自动发送） */
export function addDraftFiles(conv: string, list: FileList | File[]): string {
  const files: File[] = Array.from(list);
  const room: number = UPLOAD_MAX_FILES - getAttachments(conv).length;
  const notes: string[] = [];
  if (files.length > room) notes.push(`一句话最多 ${UPLOAD_MAX_FILES} 个附件，多的没加`);
  const next: Attachment[] = [];
  for (const f of files.slice(0, Math.max(0, room))) {
    if (f.size > UPLOAD_MAX_BYTES) {
      notes.push(`${f.name} 超过 ${UPLOAD_MAX_BYTES / 1024 / 1024} MB，没加`);
      continue;
    }
    if (!f.size) {
      notes.push(`${f.name} 是空文件，没加`);
      continue;
    }
    const key: string = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    const image: boolean = f.type.startsWith('image/');
    const name: string = nameOf(f);
    blobs.set(key, f);
    next.push({ key, name, mime: f.type || 'application/octet-stream', size: f.size, image, phase: 'uploading', progress: 0, at: Date.now() });
    if (image) void thumbOf(f).then((thumb?: string) => thumb && blobs.has(key) && patch(conv, key, { thumb }));
    void upload(conv, key, f, name);
  }
  if (next.length) setList(conv, (cur: Attachment[]) => [...cur, ...next]);
  return notes.join('；');
}

/** 一个对话（conv：话题、管家、负责人的 key）的草稿附件：add 选进来就开始传，remove 删掉并中断上传，retry 重传失败的，clear 发出后清空 */
export function useAttachments(conv: string): {
  items: Attachment[];
  add: (files: FileList | File[]) => string;
  remove: (key: string) => void;
  retry: (key: string) => void;
  clear: () => void;
  ready: boolean;
  files: SayFile[];
  reuseImages: string[];
} {
  const items: Attachment[] = useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => getAttachments(conv),
  );
  const add = (list: FileList | File[]): string => addDraftFiles(conv, list);
  const remove = (key: string): void => {
    abortUpload(key);
    blobs.delete(key);
    setList(conv, (cur: Attachment[]) => cur.filter((a: Attachment) => a.key !== key));
  };
  const retry = (key: string): void => {
    const f: File | undefined = blobs.get(key);
    const a: Attachment | undefined = getAttachments(conv).find((x: Attachment) => x.key === key);
    if (f && a) void upload(conv, key, f, a.name);
  };
  const clear = (): void => {
    for (const a of getAttachments(conv)) {
      abortUpload(a.key);
      blobs.delete(a.key);
    }
    setList(conv, () => []);
  };
  const ready: boolean = items.every((a: Attachment) => a.phase === 'done');
  const files: SayFile[] = items.filter((a: Attachment) => a.file).map((a: Attachment) => a.file as SayFile);
  const reuseImages: string[] = items.filter((a: Attachment) => a.reuseId).map((a: Attachment) => a.reuseId as string);
  return { items, add, remove, retry, clear, ready, files, reuseImages };
}
