/* W50 UI-B5：长对话整条消息块滑窗（feedWindow）+ 共享 ResizeObserver + UP-13 展开态跨滑窗保活。
 * 原则：
 * 1. 按整条消息块（Group）为单位滑窗裁剪，绝不使用 content-visibility: auto（防 iOS 上滑狂跳）；
 * 2. 以真实测量高度表（heightBook）+ 默认估高计算 topSpacerPx / bottomSpacerPx，保障滚动条比例与定位稳定；
 * 3. JumpRail 跳转目标（anchorIndex）同步并入滑窗 [start, end)，确保目标 [data-seq] 首帧在 DOM 中可命中；
 * 4. UP-13 手机端已展开长回复按 topicKey + messageKey 外置记录，滚出滑窗期间以零高度隐藏保活（不卸载 React 实例），
 *    滚回视口时展开态完好无损；
 * 5. 全局单例共享 ResizeObserver + 单帧 rAF 合并批处理，避免长对话挂载数十个独立 ResizeObserver。 */

export const DEFAULT_GROUP_HEIGHT_DESKTOP = 180;
export const DEFAULT_GROUP_HEIGHT_MOBILE = 200;
/** 桌面与手机端启用滑窗的组数门槛：短对话直接全挂零开销 */
export const SLIDE_THRESHOLD_DESKTOP = 36;
export const SLIDE_THRESHOLD_MOBILE = 18;
/** 滑窗每次最多挂载的整条消息块数（含上下 overscan） */
export const WINDOW_MAX_DESKTOP = 34;
export const WINDOW_MAX_MOBILE = 16;
/** 视口上下预留缓冲块数 */
export const OVERSCAN_DESKTOP = 8;
export const OVERSCAN_MOBILE = 4;

export interface FeedWindowInput {
  keys: readonly string[];
  heights: ReadonlyMap<string, number>;
  scrollTop: number;
  viewportHeight: number;
  desktop: boolean;
  followBottom: boolean;
  /** JumpRail / URL 跳转目标组下标；给出时强制保证其落在 [start, end) 内 */
  anchorIndex?: number | null;
}

export interface FeedWindowResult {
  start: number;
  end: number;
  topSpacerPx: number;
  bottomSpacerPx: number;
  totalHeightPx: number;
  windowed: boolean;
}

const heightOf = (key: string, heights: ReadonlyMap<string, number>, fallback: number): number => {
  const h: number | undefined = heights.get(key);
  return h !== undefined && Number.isFinite(h) && h > 16 ? h : fallback;
};

/**
 * 按整条消息块计算滑窗 [start, end) 及上下 spacer 高度。
 * - 短对话（<= threshold）直接全量挂载（start=0, end=len, spacers=0）；
 * - 锚点跳转（anchorIndex >= 0）优先围绕 anchorIndex 开窗，保证目标 DOM 立即可查且位于视口内；
 * - 跟随贴底（followBottom=true）挂载最末 maxCount 组，bottomSpacerPx=0；
 * - 其余按 scrollTop + viewportHeight 在前缀和上二分查找可视区间并扩展 overscan，窗口上限受 maxCount 约束。
 */
export function computeFeedWindow(input: FeedWindowInput): FeedWindowResult {
  const { keys, heights, scrollTop, viewportHeight, desktop, followBottom, anchorIndex } = input;
  const len: number = keys.length;
  const fallback: number = desktop ? DEFAULT_GROUP_HEIGHT_DESKTOP : DEFAULT_GROUP_HEIGHT_MOBILE;
  const threshold: number = desktop ? SLIDE_THRESHOLD_DESKTOP : SLIDE_THRESHOLD_MOBILE;
  const maxCount: number = desktop ? WINDOW_MAX_DESKTOP : WINDOW_MAX_MOBILE;
  const overscan: number = desktop ? OVERSCAN_DESKTOP : OVERSCAN_MOBILE;

  if (len === 0) {
    return { start: 0, end: 0, topSpacerPx: 0, bottomSpacerPx: 0, totalHeightPx: 0, windowed: false };
  }

  // 构建前缀和数组 offsets[i] = 第 i 组顶边相对列表起点的像素偏移
  const offsets: number[] = new Array(len + 1);
  offsets[0] = 0;
  for (let i = 0; i < len; i += 1) {
    offsets[i + 1] = offsets[i] + heightOf(keys[i], heights, fallback);
  }
  const totalHeightPx: number = offsets[len];

  if (len <= threshold) {
    return { start: 0, end: len, topSpacerPx: 0, bottomSpacerPx: 0, totalHeightPx, windowed: false };
  }

  let start = 0;
  let end = len;

  if (typeof anchorIndex === 'number' && anchorIndex >= 0 && anchorIndex < len) {
    const before: number = Math.min(overscan, Math.floor(maxCount / 3));
    start = Math.max(0, anchorIndex - before);
    end = Math.min(len, start + maxCount);
    start = Math.max(0, end - maxCount);
  } else if (followBottom || viewportHeight <= 0) {
    end = len;
    start = Math.max(0, len - maxCount);
  } else {
    const viewTop: number = Math.max(0, scrollTop);
    const viewBottom: number = viewTop + Math.max(200, viewportHeight);
    // 二分查找第一条底边 > viewTop 的消息块
    let lo = 0;
    let hi = len - 1;
    while (lo < hi) {
      const mid: number = (lo + hi) >> 1;
      if (offsets[mid + 1] > viewTop) hi = mid;
      else lo = mid + 1;
    }
    const firstVis: number = lo;
    // 二分查找最后一条顶边 < viewBottom 的消息块
    lo = firstVis;
    hi = len - 1;
    while (lo < hi) {
      const mid: number = (lo + hi + 1) >> 1;
      if (offsets[mid] < viewBottom) lo = mid;
      else hi = mid - 1;
    }
    const lastVis: number = lo;
    start = Math.max(0, firstVis - overscan);
    end = Math.min(len, lastVis + 1 + overscan);
    // 手机在末屏附近沿用贴底的整窗。越过跟随阈值时若一次拆掉十来组，
    // 高度稍有偏差就会把滚动位置夹回底部，下一帧又把这批消息挂回来。
    if (!desktop && end === len && end - start <= maxCount) {
      start = Math.max(0, end - maxCount);
    } else if (end - start > maxCount) {
      const center: number = Math.floor((firstVis + lastVis) / 2);
      start = Math.max(0, center - Math.floor(maxCount / 2));
      end = Math.min(len, start + maxCount);
      start = Math.max(0, end - maxCount);
    }
  }

  const topSpacerPx: number = offsets[start];
  const bottomSpacerPx: number = totalHeightPx - offsets[end];
  return { start, end, topSpacerPx, bottomSpacerPx, totalHeightPx, windowed: true };
}

/**
 * 计算本次应保持挂载的组下标（升序去重）：
 * 常规滑窗 [start, end) 加上需要保活的 pinnedIndices（例如手机端已展开的 UP-13 长回复，滚出滑窗时不卸载 React 状态）。
 */
export function computeMountedIndices(start: number, end: number, pinnedIndices: readonly number[] = []): number[] {
  const before: number[] = [];
  const after: number[] = [];
  for (const idx of pinnedIndices) {
    if (!Number.isInteger(idx) || idx < 0) continue;
    if (idx < start) before.push(idx);
    else if (idx >= end) after.push(idx);
  }
  if (before.length > 1) before.sort((a, b) => a - b);
  if (after.length > 1) after.sort((a, b) => a - b);
  const out: number[] = [];
  const pushUnique = (idx: number): void => {
    if (out.length === 0 || out[out.length - 1] !== idx) out.push(idx);
  };
  for (const i of before) pushUnique(i);
  for (let i = start; i < end; i += 1) pushUnique(i);
  for (const i of after) pushUnique(i);
  return out;
}

/**
 * 判断滚动容器上的 pointerdown 是否落在原生滚动条轨道/滑块上：
 * - 经典滚动条：offsetWidth > clientWidth，落点在右侧滚动条区域（或 RTL 左侧）；
 * - macOS 覆盖式滚动条（offsetWidth === clientWidth）：直接点在容器右缘 <= 18px 内。
 */
export function isScrollbarPointerDown(opts: {
  targetIsContainer: boolean;
  clientX: number;
  rectLeft: number;
  rectRight: number;
  clientWidth: number;
  offsetWidth: number;
  scrollHeight: number;
  clientHeight: number;
}): boolean {
  if (opts.scrollHeight <= opts.clientHeight + 1) return false;
  const barWidth: number = Math.max(0, opts.offsetWidth - opts.clientWidth);
  if (barWidth > 0) {
    if (opts.clientX >= opts.rectLeft + opts.clientWidth - 2) return true;
    if (opts.targetIsContainer && opts.clientX <= opts.rectLeft + barWidth + 2 && opts.clientX < opts.rectLeft + opts.clientWidth / 4) return true;
    return false;
  }
  return opts.targetIsContainer && opts.clientX >= opts.rectRight - 18;
}

/**
 * 用户拖动原生滚动条或非滚轮方式滚离当前 JumpRail/URL 锚点时，判定是否应立即释放 anchorIndex，
 * 避免 computeFeedWindow 持续按旧锚点锁死滑窗而呈现整屏空白占位。
 */
export function shouldReleaseAnchorOnScroll(opts: {
  anchorIndex: number | null;
  anchorLanded: boolean;
  candidateStart: number;
  candidateEnd: number;
  scrollTop: number;
  anchorScrollTop: number | null;
  scrollbarDragging: boolean;
}): boolean {
  if (opts.anchorIndex === null || opts.anchorIndex < 0) return false;
  if (opts.scrollbarDragging) return true;
  if (!opts.anchorLanded) return false;
  const anchorInCandidate: boolean = opts.anchorIndex >= opts.candidateStart && opts.anchorIndex < opts.candidateEnd;
  if (!anchorInCandidate) return true;
  if (opts.anchorScrollTop !== null && Math.abs(opts.scrollTop - opts.anchorScrollTop) > 48) {
    return true;
  }
  return false;
}

/* ================= UP-13 展开态跨滑窗保活存储 ================= */

/** UP-13 长回复展开态的稳定消息键：chatTurn 与 Conversation 共享同一键名 */
export function replyExpandKey(turn: { key?: string; seq?: number }): string {
  return turn.key || (turn.seq ? `seq:${turn.seq}` : '');
}

/**
 * 根据当前展示态（foldedBody）计算点击「展开/收起」后的目标展开态：
 * - 当前折叠（foldedBody=true）-> 展开（true）；
 * - 当前展开（foldedBody=false，含 hl=true 临时展开态）-> 收起（false），避免 bodyExpanded 与 store 状态反转。
 */
export function resolveReplyToggle(opts: { foldedBody: boolean }): boolean {
  return opts.foldedBody;
}

export interface ExpandedReplyStore {
  isExpanded: (topicKey: string, msgId: string) => boolean;
  setExpanded: (topicKey: string, msgId: string, expanded: boolean) => void;
  toggleExpanded: (topicKey: string, msgId: string) => boolean;
  expandedIdsOf: (topicKey: string) => ReadonlySet<string>;
  clearTopic: (topicKey: string) => void;
  subscribe: (listener: () => void) => () => void;
}

const EMPTY_SET: ReadonlySet<string> = new Set<string>();
const MAX_STORED_TOPICS = 40;

export function createExpandedReplyStore(): ExpandedReplyStore {
  const byTopic = new Map<string, Set<string>>();
  const listeners = new Set<() => void>();
  const notify = (): void => {
    for (const fn of [...listeners]) fn();
  };
  return {
    isExpanded(topicKey: string, msgId: string): boolean {
      return byTopic.get(topicKey)?.has(msgId) ?? false;
    },
    setExpanded(topicKey: string, msgId: string, expanded: boolean): void {
      if (!topicKey || !msgId) return;
      let set: Set<string> | undefined = byTopic.get(topicKey);
      let changed = false;
      if (expanded) {
        if (!set) {
          set = new Set<string>();
          byTopic.set(topicKey, set);
          if (byTopic.size > MAX_STORED_TOPICS) {
            const oldest: string | undefined = byTopic.keys().next().value;
            if (oldest !== undefined) byTopic.delete(oldest);
          }
        }
        if (!set.has(msgId)) {
          set.add(msgId);
          changed = true;
        }
      } else if (set && set.has(msgId)) {
        set.delete(msgId);
        changed = true;
        if (set.size === 0) byTopic.delete(topicKey);
      }
      if (changed) notify();
    },
    toggleExpanded(topicKey: string, msgId: string): boolean {
      const next: boolean = !(byTopic.get(topicKey)?.has(msgId) ?? false);
      this.setExpanded(topicKey, msgId, next);
      return next;
    },
    expandedIdsOf(topicKey: string): ReadonlySet<string> {
      return byTopic.get(topicKey) ?? EMPTY_SET;
    },
    clearTopic(topicKey: string): void {
      if (byTopic.delete(topicKey)) notify();
    },
    subscribe(listener: () => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}

/** 全站共享的 UP-13 展开态记录（切出滑窗甚至暂切页面再返回都不丢） */
export const expandedReplyStore: ExpandedReplyStore = createExpandedReplyStore();

/* ================= 共享单例 ResizeObserver（单帧 rAF 合并批处理） ================= */

type ResizeCallback = (el: Element) => void;

type ResizeBoxKey = ResizeObserverBoxOptions;

interface SharedRoBucket {
  ro: ResizeObserver;
  callbacksByTarget: Map<Element, Set<ResizeCallback>>;
  pendingTargets: Set<Element>;
}

const roBuckets = new Map<ResizeBoxKey, SharedRoBucket>();
let flushRaf = 0;

function flushResizes(): void {
  flushRaf = 0;
  for (const bucket of roBuckets.values()) {
    if (bucket.pendingTargets.size === 0) continue;
    const batch: Element[] = [...bucket.pendingTargets];
    bucket.pendingTargets.clear();
    for (const el of batch) {
      const cbs: Set<ResizeCallback> | undefined = bucket.callbacksByTarget.get(el);
      if (!cbs) continue;
      for (const cb of [...cbs]) cb(el);
    }
  }
}

function scheduleFlush(): void {
  if (flushRaf) return;
  if (typeof requestAnimationFrame === 'function') {
    flushRaf = requestAnimationFrame(flushResizes);
  } else {
    flushResizes();
  }
}

function ensureSharedBucket(box: ResizeBoxKey): SharedRoBucket | null {
  const existing = roBuckets.get(box);
  if (existing) return existing;
  if (typeof ResizeObserver === 'undefined') return null;
  const callbacksByTarget = new Map<Element, Set<ResizeCallback>>();
  const pendingTargets = new Set<Element>();
  const ro = new ResizeObserver((entries: ResizeObserverEntry[]) => {
    for (const entry of entries) {
      if (entry.target && callbacksByTarget.has(entry.target)) {
        pendingTargets.add(entry.target);
      }
    }
    if (pendingTargets.size > 0) scheduleFlush();
  });
  const bucket: SharedRoBucket = { ro, callbacksByTarget, pendingTargets };
  roBuckets.set(box, bucket);
  return bucket;
}

/**
 * 订阅元素的尺寸变化：全站按 ResizeObserverBoxOptions（如 content-box / border-box）分桶共享单例，
 * 避免同一元素先后按不同 box 订阅时后者的 border-box 选项被前者吞掉；同帧多次触发合并为单次 rAF 回调。
 * 所有目标退订后自动 disconnect 并释放单例。
 */
export function observeResize(el: Element, cb: ResizeCallback, options?: ResizeObserverOptions): () => void {
  const box: ResizeBoxKey = options?.box ?? 'content-box';
  const bucket: SharedRoBucket | null = ensureSharedBucket(box);
  if (!bucket) return () => {};
  let cbs: Set<ResizeCallback> | undefined = bucket.callbacksByTarget.get(el);
  if (!cbs) {
    cbs = new Set<ResizeCallback>();
    bucket.callbacksByTarget.set(el, cbs);
    if (options) bucket.ro.observe(el, options);
    else bucket.ro.observe(el);
  }
  cbs.add(cb);
  let active = true;
  return () => {
    if (!active) return;
    active = false;
    const curBucket = roBuckets.get(box);
    if (!curBucket) return;
    const set: Set<ResizeCallback> | undefined = curBucket.callbacksByTarget.get(el);
    if (!set) return;
    set.delete(cb);
    if (set.size === 0) {
      curBucket.callbacksByTarget.delete(el);
      curBucket.pendingTargets.delete(el);
      curBucket.ro.unobserve(el);
    }
    if (curBucket.callbacksByTarget.size === 0) {
      curBucket.pendingTargets.clear();
      curBucket.ro.disconnect();
      roBuckets.delete(box);
    }
    if (roBuckets.size === 0 && flushRaf && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(flushRaf);
      flushRaf = 0;
    }
  };
}

/** 当前活跃的共享 ResizeObserver 实例数（按 box 分桶，0 / 1 / 2），单测用 */
export function sharedResizeObserverCount(): number {
  return roBuckets.size;
}
