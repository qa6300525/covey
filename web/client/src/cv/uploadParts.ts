/* 附件分段与上传调度策略（单测在 scripts/calib.test.mjs 与 scripts/big-data.test.mjs）。
 * - 开上传时新服务端回 part_bytes（每段原始字节，按请求体上限放大），按它切；旧服务端不带，照 UPLOAD_PART_BYTES（512 KiB）切。
 * - 同时上传文件数受并发上限约束；删卡/清空立即取消排队和在途请求；429/503 遵守 Retry-After；草稿落盘不塞图片 base64 缩略图。 */
import { UPLOAD_MAX_FILES, UPLOAD_PART_BYTES, type SayFile } from '@shared/api.interface';
import { retryAfterMs } from './imageGot';

/** 同页同时上传的附件数上限，避免一次拖入 9 个大文件打爆服务端内存护栏 */
export const MAX_UPLOAD_CONCURRENCY = 2;

const NON_RETRYABLE_STATUS = new Set([400, 401, 403, 404, 413, 422]);

/** 每段多大：服务端给的 part_bytes 是正整数、且按它切出来的段数和它说的 parts 对得上才用它，否则照 UPLOAD_PART_BYTES */
export function partBytesOf(res: { parts: number; part_bytes?: number }, size: number): number {
  const b: unknown = res.part_bytes;
  if (typeof b === 'number' && Number.isInteger(b) && b > 0 && Math.ceil(size / b) === res.parts) return b;
  return UPLOAD_PART_BYTES;
}

/** 第 n 段在文件里的起止（[start, end)，最后一段可以短） */
export const partRange = (n: number, partBytes: number, size: number): [number, number] => [n * partBytes, Math.min(size, (n + 1) * partBytes)];

/** 是否为取消/中止产生的异常（Axios CanceledError 或标准 AbortError） */
export function isAbortError(e: unknown): boolean {
  if (!e || typeof e !== 'object') return false;
  const err = e as { name?: string; code?: string };
  return err.name === 'AbortError' || err.name === 'CanceledError' || err.code === 'ERR_CANCELED';
}

/** 上传失败是否值得重试：已取消或客户端明确错误（400/401/403/404/413/422）直接失败不再白等 */
export function isRetryableUploadError(e: unknown): boolean {
  if (isAbortError(e)) return false;
  const status = (e as { response?: { status?: number } })?.response?.status;
  if (typeof status === 'number' && NON_RETRYABLE_STATUS.has(status)) return false;
  return true;
}

/** 失败重试前的退避时长（毫秒）：优先遵守服务端 Retry-After，否则按尝试次数递增 */
export function uploadRetryDelayMs(e: unknown, attempt: number, nowMs: number = Date.now()): number {
  const fallback = 600 * (attempt + 1);
  const headers = (e as { response?: { headers?: Record<string, unknown> } })?.response?.headers;
  return retryAfterMs(headers, fallback, nowMs);
}

/** 支持 AbortSignal 的等待：删卡取消时立即唤醒并抛 AbortError，不空等退避计时器 */
export function sleepWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) {
    const err = new Error('上传已取消');
    err.name = 'AbortError';
    return Promise.reject(err);
  }
  if (ms <= 0) return Promise.resolve();
  return new Promise<void>((resolve, reject) => {
    const onAbort = (): void => {
      clearTimeout(timer);
      const err = new Error('上传已取消');
      err.name = 'AbortError';
      reject(err);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

/** 落盘 localStorage 前剥掉图片 dataURL 缩略图，避免草稿挤爆配额；仅保留已完成且带文件句柄或复用原图标识的元数据 */
export function stripThumbsForStorage<T extends { phase: string; file?: unknown; reuseId?: string; thumb?: string }>(items: T[]): Omit<T, 'thumb'>[] {
  const kept: Omit<T, 'thumb'>[] = [];
  for (const item of items) {
    if (item.phase !== 'done' || !(item.file || item.reuseId)) continue;
    const { thumb: _drop, ...rest } = item;
    kept.push(rest);
  }
  return kept;
}

export interface UploadQueue {
  enqueue: (key: string, run: () => Promise<void>) => Promise<void>;
  cancel: (key: string) => void;
  stats: () => { active: number; queued: number };
}

/** 固定并发上限的上传排队器：支持按 key 取消尚未开始的任务 */
export function createUploadQueue(maxConcurrent: number = MAX_UPLOAD_CONCURRENCY): UploadQueue {
  const cap = Math.max(1, maxConcurrent);
  let active = 0;
  const waiting: { key: string; run: () => Promise<void>; resolve: () => void }[] = [];

  const pump = (): void => {
    while (active < cap && waiting.length > 0) {
      const next = waiting.shift();
      if (!next) break;
      active += 1;
      void next
        .run()
        .catch(() => undefined)
        .finally(() => {
          active -= 1;
          next.resolve();
          pump();
        });
    }
  };

  const enqueue = (key: string, run: () => Promise<void>): Promise<void> =>
    new Promise<void>((resolve) => {
      waiting.push({ key, run, resolve });
      pump();
    });

  const cancel = (key: string): void => {
    for (let i = waiting.length - 1; i >= 0; i -= 1) {
      if (waiting[i].key === key) {
        const [dropped] = waiting.splice(i, 1);
        dropped.resolve();
      }
    }
  };

  return {
    enqueue,
    cancel,
    stats: () => ({ active, queued: waiting.length }),
  };
}

const REUSE_IMAGE_ID_RE = /^[0-9a-f]{16,64}$/iu;

export interface RestorableDraftAttachment {
  key: string;
  name: string;
  mime: string;
  size: number;
  image: boolean;
  thumb?: string;
  at?: number;
  phase: 'uploading' | 'done' | 'failed';
  progress: number;
  error?: string;
  file?: SayFile;
  reuseId?: string;
}

export interface RestoreAttachmentsResult {
  added: number;
  skippedLimit: number;
  skippedDuplicate: number;
  skippedInvalid: number;
}

export interface RestoreAttachmentsInput {
  files?: readonly { id?: string; name: string; mime: string; size?: number; src?: string }[];
  reuseImages?: readonly string[];
  localSrcById?: Readonly<Record<string, string>>;
}

/**
 * 纯函数：把撤回或失败消息中的已上传文件与历史复用图片合并进草稿附件列表。
 * - 严格按精确图片 id 匹配本地预览缩略图（绝不按下标错配）；
 * - 超过 maxFiles 上限的合法条目全部记入 skippedLimit，便于界面明确提醒用户而非悄悄截断。
 */
export function applyRestoreDraftAttachments(
  current: readonly RestorableDraftAttachment[],
  input: RestoreAttachmentsInput,
  opts: {
    maxFiles?: number;
    now?: number;
    lookupLocalSrc?: (id: string) => string | undefined;
    onFileRestored?: (fileId: string, key: string) => void;
  } = {},
): { items: RestorableDraftAttachment[]; result: RestoreAttachmentsResult } {
  const incomingFiles = input.files ?? [];
  const incomingReuse = input.reuseImages ?? [];
  if (!incomingFiles.length && !incomingReuse.length) {
    return {
      items: current as RestorableDraftAttachment[],
      result: { added: 0, skippedLimit: 0, skippedDuplicate: 0, skippedInvalid: 0 },
    };
  }
  const maxFiles: number = opts.maxFiles ?? UPLOAD_MAX_FILES;
  const now: number = opts.now ?? Date.now();
  const existingFileIds = new Set<string>(current.map((a) => a.file?.id).filter((x): x is string => Boolean(x)));
  const existingReuseIds = new Set<string>(current.map((a) => a.reuseId).filter((x): x is string => Boolean(x)));
  const next: RestorableDraftAttachment[] = [...current];
  let added = 0;
  let skippedLimit = 0;
  let skippedDuplicate = 0;
  let skippedInvalid = 0;

  for (const f of incomingFiles) {
    const fid: string = (f.id ?? '').trim();
    if (!fid || !f.size || f.size <= 0) {
      skippedInvalid += 1;
      continue;
    }
    if (existingFileIds.has(fid)) {
      skippedDuplicate += 1;
      continue;
    }
    if (next.length >= maxFiles) {
      skippedLimit += 1;
      continue;
    }
    existingFileIds.add(fid);
    const image: boolean = f.mime.startsWith('image/');
    const key: string = `restored-f-${fid.slice(0, 12)}-${now.toString(36)}`;
    opts.onFileRestored?.(fid, key);
    const preview: string | undefined = image ? (f.src || opts.lookupLocalSrc?.(fid)) : undefined;
    next.push({
      key,
      name: f.name,
      mime: f.mime,
      size: f.size,
      image,
      ...(preview ? { thumb: preview } : {}),
      at: now,
      phase: 'done',
      progress: 1,
      file: { id: fid, name: f.name, mime: f.mime, size: f.size },
    });
    added += 1;
  }

  const localSrcById = input.localSrcById ?? {};
  incomingReuse.forEach((rawId: string, idx: number) => {
    const id: string = rawId.trim().toLowerCase();
    if (!REUSE_IMAGE_ID_RE.test(id)) {
      skippedInvalid += 1;
      return;
    }
    if (existingReuseIds.has(id)) {
      skippedDuplicate += 1;
      return;
    }
    if (next.length >= maxFiles) {
      skippedLimit += 1;
      return;
    }
    existingReuseIds.add(id);
    const key: string = `restored-r-${id.slice(0, 12)}-${now.toString(36)}`;
    const preview: string | undefined = localSrcById[id] || opts.lookupLocalSrc?.(id);
    next.push({
      key,
      name: incomingReuse.length > 1 ? `原图 ${idx + 1}` : '原图',
      mime: 'image/png',
      size: 0,
      image: true,
      ...(preview ? { thumb: preview } : {}),
      at: now,
      phase: 'done',
      progress: 1,
      reuseId: id,
    });
    added += 1;
  });

  return {
    items: added > 0 ? next : (current as RestorableDraftAttachment[]),
    result: { added, skippedLimit, skippedDuplicate, skippedInvalid },
  };
}
