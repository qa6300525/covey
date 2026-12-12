/** 列表里的东西挪位置时滑过去，不是一下跳过去（T1002）。
 *
 * 同步每秒一次：来了一件等你的事、一个话题做完，看板的卡、侧栏的行、右栏的最近交付就整体往下挪一截（实测 21~77px），
 * 正在看的东西从眼前跳走，像网页。这里盯着一个容器：容器里有东西变了（React 的哪一层画的都算，所以用 MutationObserver，
 * 它在浏览器画下一帧之前回调），就把选中的元素和上一次的位置比，挪了的先按回原位、再 200ms 滑到新位置；新出现的淡入。
 * 只动 transform 和透明度（docs/ui.md 第 9 节）；系统开了“减少动态效果”时不动；容器自己变大小（窗口、栏宽）只记新位置、不动。
 */
import { useEffect, useState } from 'react';
import { whenIdle } from '@client/src/lib/idle';
import { bootQuiet } from '@client/src/lib/bootQuiet';

/** 一次新冒出来超过这么多个（展开侧栏、展开“其余 N 个”、首屏整列换上），只记位置不动画（T1081 二期：侧栏展开一次起 80 多个动画，INP 592 毫秒） */
export const FLIP_MAX_ADDED = 8;
/** 这一批变化要不要动：上一次没有东西（刚展开、刚挂上）、一下冒出太多、冷启静默期里，都不动 */
export const flipAnimates = (before: number, added: number, quiet: boolean): boolean => before > 0 && added <= FLIP_MAX_ADDED && !quiet;

const MS = 200;

/** 自己点的那一下引起的挪动（置顶、取消置顶、筛选切换等）：这段时间里的变化只记新位置、不滑动；
 *  传入 scope 时仅静默对应容器（如侧栏 'sidebar'），不波及同屏看板；省略 scope 时按全局静默兼容旧调用方 */
let globalStillUntil = 0;
const scopedStillUntil = new Map<string, number>();

export function holdStill(ms: number, scope?: string): void {
  if (typeof performance === 'undefined') return;
  const until: number = performance.now() + ms;
  if (!scope) {
    globalStillUntil = Math.max(globalStillUntil, until);
    return;
  }
  scopedStillUntil.set(scope, Math.max(scopedStillUntil.get(scope) ?? 0, until));
}

/** 主动解除某个容器作用域的静默期（如鼠标移出侧栏准备平滑收起暂留行时） */
export function clearHoldStill(scope: string): void {
  scopedStillUntil.delete(scope);
}

/** 判断指定容器作用域此刻是否处于静默期 */
export function isHeldStill(scope?: string, now?: number): boolean {
  const t: number = now ?? (typeof performance !== 'undefined' ? performance.now() : 0);
  if (t < globalStillUntil) return true;
  return scope ? t < (scopedStillUntil.get(scope) ?? 0) : false;
}
const EASE = 'cubic-bezier(.22,1,.36,1)';
const ID = 'cv-flip';

type RectLike = { top: number; bottom: number; height: number };
type BoxLike = { scrollTop: number; clientHeight: number; getBoundingClientRect: () => RectLike };
type Measurable = { getBoundingClientRect: () => RectLike };

export interface VisibleOffsetOptions {
  /** 由 IntersectionObserver 维护的视口内集合；传入时跳过视口外节点，不触发其布局测量 */
  visible?: ReadonlySet<Element>;
  /** 视口上下扩展余量（px） */
  margin?: number;
  /** 窗口高度；未传时取 window.innerHeight */
  viewportHeight?: number;
}

/** 仅收集容器与视口交集内的元素纵向位置：避免对屏外元素调用 getBoundingClientRect 击穿 content-visibility: auto */
export function collectVisibleOffsets<E extends Measurable>(
  box: BoxLike,
  els: readonly E[],
  opts: VisibleOffsetOptions = {},
): Map<E, number> {
  const boxRect: RectLike = box.getBoundingClientRect();
  const base: number = boxRect.top - box.scrollTop;
  const margin: number = opts.margin ?? 80;
  const winH: number = opts.viewportHeight ?? (typeof window !== 'undefined' ? window.innerHeight : 0);
  const visTop: number = Math.max(0, boxRect.top) - margin;
  const visBottom: number = (winH > 0 ? Math.min(winH, boxRect.bottom) : boxRect.bottom) + margin;
  const out = new Map<E, number>();
  if (opts.visible) {
    for (const el of els) {
      if (!opts.visible.has(el as unknown as Element)) continue;
      const r: RectLike = el.getBoundingClientRect();
      if (r.bottom >= visTop && r.top <= visBottom) out.set(el, r.top - base);
    }
    return out;
  }
  let seenInView = false;
  for (const el of els) {
    const r: RectLike = el.getBoundingClientRect();
    if (r.top > visBottom) {
      if (seenInView || r.top > visBottom + Math.max(box.clientHeight, 300)) break;
      continue;
    }
    if (r.bottom < visTop) continue;
    seenInView = true;
    out.set(el, r.top - base);
  }
  return out;
}

/** 位置变化里哪些要动、怎么动：纯函数，单测见 web/scripts/flip.test.mjs；
 *  scrollShift 为滚动锚定（Scroll Anchoring）在两次测量间自动补偿的 scrollTop 差值，扣减后只对真实屏幕位移起动画 */
export function moves(
  before: Map<Element, number>,
  after: Map<Element, number>,
  limit: number,
  scrollShift = 0,
): { el: Element; dy: number | null }[] {
  const out: { el: Element; dy: number | null }[] = [];
  for (const [el, y] of after) {
    const was: number | undefined = before.get(el);
    if (was === undefined) out.push({ el, dy: null });
    else {
      const dy: number = was + scrollShift - y;
      if (Math.abs(dy) >= 2 && Math.abs(dy) <= limit) out.push({ el, dy });
    }
  }
  return out;
}

/** 统计可视区内新出现的节点数（仅统计 after 中不在 before 里的元素，不把视口外未测量元素误算为新增） */
export function countVisibleAdded<E>(before: ReadonlyMap<E, number>, after: ReadonlyMap<E, number>): number {
  let added = 0;
  for (const el of after.keys()) {
    if (!before.has(el)) added += 1;
  }
  return added;
}

/** 融合正在运行的 FLIP 动画视觉偏移：若同一帧内或动画中途再次结算，把取消动画前读到的当前视觉位置还原成真实起点，避免丢掉首段位移 */
export function effectiveBeforeOffsets<E>(
  last: ReadonlyMap<E, number>,
  now: ReadonlyMap<E, number>,
  visualBeforeCancel?: ReadonlyMap<E, number>,
): Map<E, number> {
  if (!visualBeforeCancel || visualBeforeCancel.size === 0) return new Map<E, number>(last);
  const out = new Map<E, number>(last);
  for (const [el, visY] of visualBeforeCancel) {
    const prevLayout: number | undefined = last.get(el);
    const curLayout: number | undefined = now.get(el);
    if (prevLayout === undefined || curLayout === undefined) continue;
    out.set(el, prevLayout + (visY - curLayout));
  }
  return out;
}

export interface FlipSettlePlanInput {
  lastCount: number;
  newlyObservedCount: number;
  last: ReadonlyMap<Element, number>;
  now: ReadonlyMap<Element, number>;
  limit: number;
  scrollShift: number;
  quiet: boolean;
  visualBeforeCancel?: ReadonlyMap<Element, number>;
}

/** 计算单次 FLIP 结算是否起动画及每个可视节点的补间位移（纯函数，便于直接测视口外剔除、同帧连结与滚动锚定） */
export function planFlipMoves(input: FlipSettlePlanInput): {
  willAnimate: boolean;
  added: number;
  items: { el: Element; dy: number | null }[];
} {
  const added: number = input.newlyObservedCount > FLIP_MAX_ADDED
    ? input.newlyObservedCount
    : countVisibleAdded(input.last, input.now);
  const willAnimate: boolean = flipAnimates(input.lastCount, added, input.quiet);
  if (!willAnimate) return { willAnimate: false, added, items: [] };
  const effectiveBefore = effectiveBeforeOffsets(input.last, input.now, input.visualBeforeCancel);
  return {
    willAnimate: true,
    added,
    items: moves(effectiveBefore, input.now as Map<Element, number>, input.limit, input.scrollShift),
  };
}

/** 两次挑出来的元素是不是同一批、同样的顺序（只改了字、没增删换序）：纯函数，单测见 web/scripts/flip.test.mjs */
export function sameOrder(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && a.every((x: unknown, i: number) => x === b[i]);
}

/**
 * 返回的是回调 ref：挂到容器上（`ref={flip}`），容器换了、晚一点才挂上都接得上。
 * 在 MutationObserver 微任务里（浏览器绘制本帧之前）同步结算同批结构变更，避免先闪到新位置再下一帧回拽；
 * 仅监听 childList（不监听 characterData），并用 IntersectionObserver 追踪视口内元素，仅测量可见元素，
 * 避免全量 getBoundingClientRect 击穿 content-visibility: auto。系统开了“减少动态效果”时什么都不做。
 */
export function useFlip<T extends HTMLElement>(selector: string, enabled = true, scope?: string): (node: T | null) => void {
  const [box, setBox] = useState<T | null>(null);
  useEffect(() => {
    if (!enabled || !box || typeof MutationObserver === 'undefined' || typeof box.animate !== 'function') return undefined;
    const still: boolean = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    if (still) return undefined;
    const pick = (): Element[] => [...box.querySelectorAll(selector)];
    const visible = new Set<Element>();
    const observed = new Set<Element>();
    let ioReady = false;
    let lastEls: Element[] = pick();
    let last: Map<Element, number> = collectVisibleOffsets(box, lastEls);
    let lastScrollTop: number = box.scrollTop;
    let lastScrollHeight: number = box.scrollHeight;
    let cancelIdle: (() => void) | null = null;
    // 仅在容器总高未变（纯用户滚动，非视口上方高度变化触发的浏览器滚动锚定）时同步基准 scrollTop
    const onScroll = (): void => {
      if (box.scrollHeight === lastScrollHeight) lastScrollTop = box.scrollTop;
    };
    box.addEventListener('scroll', onScroll, { passive: true });

    const io: IntersectionObserver | null = typeof IntersectionObserver === 'undefined'
      ? null
      : new IntersectionObserver(
          (entries: IntersectionObserverEntry[]) => {
            ioReady = true;
            // rootBounds 带上了 rootMargin（80px）偏移，不能直接拿来当容器原点；
            // 仅在有进入视口的条目时读取一次 box.getBoundingClientRect().top，与 collectVisibleOffsets 保持同一坐标系
            let base: number | null = null;
            for (const entry of entries) {
              if (entry.isIntersecting) {
                visible.add(entry.target);
                if (base === null) base = box.getBoundingClientRect().top - box.scrollTop;
                last.set(entry.target, entry.boundingClientRect.top - base);
              } else {
                visible.delete(entry.target);
                last.delete(entry.target);
              }
            }
          },
          { root: box, rootMargin: '80px 0px' },
        );

    const syncObserved = (els: readonly Element[]): Element[] => {
      if (!io) return [];
      const curSet = new Set<Element>(els);
      for (const old of observed) {
        if (!curSet.has(old)) {
          io.unobserve(old);
          observed.delete(old);
          visible.delete(old);
        }
      }
      const added: Element[] = [];
      for (const el of els) {
        if (!observed.has(el)) {
          observed.add(el);
          io.observe(el);
          added.push(el);
        }
      }
      return added;
    };
    syncObserved(lastEls);

    const measure = (els: readonly Element[], extraVisible?: readonly Element[]): Map<Element, number> => {
      if (!io || !ioReady) return collectVisibleOffsets(box, els);
      if (!extraVisible || extraVisible.length === 0) {
        return collectVisibleOffsets(box, els, { visible });
      }
      const visScope = new Set<Element>(visible);
      for (const el of extraVisible) visScope.add(el);
      return collectVisibleOffsets(box, els, { visible: visScope });
    };

    const remeasure = (): void => {
      cancelIdle = null;
      lastEls = pick();
      syncObserved(lastEls);
      last = measure(lastEls);
      lastScrollTop = box.scrollTop;
      lastScrollHeight = box.scrollHeight;
    };
    const heldStill = (): boolean => isHeldStill(scope);
    const settle = (): void => {
      if (!box.isConnected) return;
      const els: Element[] = pick();
      if (sameOrder(lastEls, els)) {
        if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
        return;
      }
      cancelIdle?.();
      cancelIdle = null;
      const newlyObserved: Element[] = syncObserved(els);
      const quiet: boolean = bootQuiet() || heldStill();
      // 取消正在滑的 FLIP 动画前，分两遍“先统一读、再统一取消”，避免循环内交替读写触发布局抖动，并供同帧连结/中途打断还原真实起点
      const toCancel: Animation[] = [];
      const visualBeforeCancel = new Map<Element, number>();
      let baseBefore: number | null = null;
      for (const el of (ioReady ? visible : els)) {
        const activeFlips: Animation[] = el.getAnimations().filter((a: Animation) => a.id === ID);
        if (activeFlips.length === 0) continue;
        if (!quiet) {
          if (baseBefore === null) baseBefore = box.getBoundingClientRect().top - box.scrollTop;
          visualBeforeCancel.set(el, el.getBoundingClientRect().top - baseBefore);
        }
        for (const a of activeFlips) toCancel.push(a);
      }
      for (const a of toCancel) a.cancel();
      // 批量展开（超过动画上限）不额外测量未上屏的新增节点，交给 IntersectionObserver 异步补齐可见集
      const measureExtra: Element[] | undefined = !quiet && newlyObserved.length > 0 && newlyObserved.length <= FLIP_MAX_ADDED
        ? newlyObserved
        : undefined;
      const now: Map<Element, number> = measure(els, measureExtra);
      if (ioReady && measureExtra) {
        for (const el of measureExtra) {
          if (now.has(el)) visible.add(el);
        }
      }
      const nowScrollTop: number = box.scrollTop;
      const scrollShift: number = nowScrollTop - lastScrollTop;
      const plan = planFlipMoves({
        lastCount: lastEls.length,
        newlyObservedCount: newlyObserved.length,
        last,
        now,
        limit: Math.max(box.clientHeight, 400) * 1.5,
        scrollShift,
        quiet,
        visualBeforeCancel,
      });
      if (plan.willAnimate) {
        for (const { el, dy } of plan.items) {
          const a: Animation = dy === null
            ? el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: MS, easing: 'ease-out' })
            : el.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { duration: MS, easing: EASE });
          a.id = ID;
        }
      }
      lastEls = els;
      last = now;
      lastScrollTop = nowScrollTop;
      lastScrollHeight = box.scrollHeight;
    };
    const mo = new MutationObserver(settle);
    mo.observe(box, { childList: true, subtree: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
    });
    ro?.observe(box);
    return () => {
      box.removeEventListener('scroll', onScroll);
      mo.disconnect();
      ro?.disconnect();
      io?.disconnect();
      cancelIdle?.();
    };
  }, [box, selector, enabled, scope]);
  return setBox;
}
