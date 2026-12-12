/**
 * 聊天图片/头像/表情统一全局并发队列与 /api/images 请求构造（零外部依赖，便于单测直接验证）：
 * - 全局有界优先级队列默认上限 6，同优先级先进先出，高优先级（灯箱 > 当前可见聊天 > 列表 > 悬停预取 > 空闲预取）先出队；
 * - 支持 promote 提权（空闲预取升格为悬停/点开）与按 tag 批量取消仍在排队的预取任务；
 * - 构造 /api/images/:id 请求时，空闲预取显式携带 X-Covey-Intent: prefetch 且不带长 wait，悬停或灯箱打开再带 wait=5。
 */

export type ImImageVariant = 'thumb' | 'full';

export const IM_IMAGE_MAX_CONCURRENT = 6;
export const IM_FULL_WAIT_S = 5;

export const IM_BLOB_PRIO = {
  IDLE_PREFETCH: 0,
  HOVER_PREFETCH: 1,
  LIST: 2,
  VISIBLE_CHAT: 3,
  LIGHTBOX: 4,
} as const;

export type ImBlobPriority = (typeof IM_BLOB_PRIO)[keyof typeof IM_BLOB_PRIO];
export type ImBlobIntent = 'user' | 'poll' | 'prefetch';
export type ImPrefetchMode = 'idle' | 'hover';

export interface ImImageRequestSpec {
  url: string;
  params: { v: ImImageVariant; wait?: number };
  headers?: { 'X-Covey-Intent': ImBlobIntent };
}

/** 构造 /api/images/:id 请求参数与 X-Covey-Intent 请求头 */
export function buildImImageRequest(
  id: string,
  variant: ImImageVariant = 'thumb',
  opts: { intent?: ImBlobIntent; waitSec?: number } = {},
): ImImageRequestSpec {
  const intent: ImBlobIntent | undefined = opts.intent;
  const rawWait: number =
    variant === 'full'
      ? intent === 'prefetch'
        ? 0
        : (opts.waitSec ?? IM_FULL_WAIT_S)
      : 0;
  const wait: number = Number.isFinite(rawWait) && rawWait > 0 ? Math.min(8, Math.floor(rawWait)) : 0;
  return {
    url: `/api/images/${encodeURIComponent(id)}`,
    params: wait > 0 ? { v: variant, wait } : { v: variant },
    ...(intent ? { headers: { 'X-Covey-Intent': intent } } : {}),
  };
}

interface QueuedTask<T> {
  key: string;
  priority: number;
  seq: number;
  tag?: string;
  cancelled: boolean;
  run: () => Promise<T>;
  resolve: (val: T) => void;
  reject: (err: unknown) => void;
  onCancel?: () => T;
}

export interface ImImageQueue {
  enqueue: <T>(
    key: string,
    priority: number,
    run: () => Promise<T>,
    opts?: { tag?: string; onCancel?: () => T },
  ) => { promise: Promise<T>; cancel: () => void };
  promote: (key: string, priority: number) => void;
  cancelByTag: (tag: string) => number;
  stats: () => { active: number; queued: number; maxConcurrent: number };
}

/** 全局有界优先级并发队列（默认上限 6，同优先级先进先出，高优先级先出队） */
export function createImImageQueue(maxConcurrent: number = IM_IMAGE_MAX_CONCURRENT): ImImageQueue {
  const limit = Math.max(1, Math.floor(maxConcurrent));
  let active = 0;
  let seqCounter = 0;
  const waiting: QueuedTask<unknown>[] = [];

  const pickHighestIdx = (): number => {
    let best = 0;
    for (let i = 1; i < waiting.length; i += 1) {
      const a = waiting[i];
      const b = waiting[best];
      if (a.priority > b.priority || (a.priority === b.priority && a.seq < b.seq)) {
        best = i;
      }
    }
    return best;
  };

  const pump = (): void => {
    while (active < limit && waiting.length > 0) {
      const idx = pickHighestIdx();
      const task = waiting.splice(idx, 1)[0];
      if (!task || task.cancelled) continue;
      active += 1;
      void Promise.resolve()
        .then(() => task.run())
        .then(
          (val) => task.resolve(val),
          (err) => task.reject(err),
        )
        .finally(() => {
          active = Math.max(0, active - 1);
          pump();
        });
    }
  };

  return {
    enqueue<T>(
      key: string,
      priority: number,
      run: () => Promise<T>,
      opts?: { tag?: string; onCancel?: () => T },
    ): { promise: Promise<T>; cancel: () => void } {
      let resolveFn!: (v: T) => void;
      let rejectFn!: (e: unknown) => void;
      const promise = new Promise<T>((resolve, reject) => {
        resolveFn = resolve;
        rejectFn = reject;
      });
      const task: QueuedTask<T> = {
        key,
        priority,
        seq: (seqCounter += 1),
        tag: opts?.tag,
        cancelled: false,
        run,
        resolve: resolveFn,
        reject: rejectFn,
        onCancel: opts?.onCancel,
      };
      waiting.push(task as QueuedTask<unknown>);
      pump();
      const cancel = (): void => {
        if (task.cancelled) return;
        const pos = waiting.indexOf(task as QueuedTask<unknown>);
        if (pos === -1) return;
        task.cancelled = true;
        waiting.splice(pos, 1);
        if (task.onCancel) task.resolve(task.onCancel());
      };
      return { promise, cancel };
    },
    promote(key: string, priority: number): void {
      for (const t of waiting) {
        if (t.key === key && priority > t.priority) {
          t.priority = priority;
          if (priority > IM_BLOB_PRIO.IDLE_PREFETCH && t.tag === 'idle_prefetch') {
            t.tag = undefined;
          }
        }
      }
    },
    cancelByTag(tag: string): number {
      let removed = 0;
      for (let i = waiting.length - 1; i >= 0; i -= 1) {
        const t = waiting[i];
        if (t.tag !== tag) continue;
        t.cancelled = true;
        waiting.splice(i, 1);
        if (t.onCancel) t.resolve(t.onCancel());
        removed += 1;
      }
      return removed;
    },
    stats(): { active: number; queued: number; maxConcurrent: number } {
      return { active, queued: waiting.length, maxConcurrent: limit };
    },
  };
}
