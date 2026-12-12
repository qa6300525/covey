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

/** 自己点的那一下引起的挪动（置顶、取消置顶：置顶区多一行、少一行，T1173 用户反馈“钉一下画面抖一下”）：这段时间里的变化只记新位置、
 *  不滑动；点的那一行由调用方留在鼠标底下（PinBits.tsx keepInPlace） */
let stillUntil = 0;
export function holdStill(ms: number): void {
  if (typeof performance !== 'undefined') stillUntil = Math.max(stillUntil, performance.now() + ms);
}
const heldStill = (): boolean => typeof performance !== 'undefined' && performance.now() < stillUntil;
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

/** 位置变化里哪些要动、怎么动：纯函数，单测见 web/scripts/flip.test.mjs */
export function moves(before: Map<Element, number>, after: Map<Element, number>, limit: number): { el: Element; dy: number | null }[] {
  const out: { el: Element; dy: number | null }[] = [];
  for (const [el, y] of after) {
    const was: number | undefined = before.get(el);
    if (was === undefined) out.push({ el, dy: null });
    else if (Math.abs(was - y) >= 2 && Math.abs(was - y) <= limit) out.push({ el, dy: was - y });
  }
  return out;
}

/** 两次挑出来的元素是不是同一批、同样的顺序（只改了字、没增删换序）：纯函数，单测见 web/scripts/flip.test.mjs */
export function sameOrder(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && a.every((x: unknown, i: number) => x === b[i]);
}

/**
 * 返回的是回调 ref：挂到容器上（`ref={flip}`），容器换了、晚一点才挂上都接得上。
 * 同一帧里的结构变更并成一次放到下一帧（rAF）处理；仅监听 childList（不监听 characterData），
 * 并用 IntersectionObserver 追踪视口内元素，仅测量可见元素，避免全量 getBoundingClientRect 击穿 content-visibility: auto。
 * 系统开了“减少动态效果”时什么都不做。
 */
export function useFlip<T extends HTMLElement>(selector: string, enabled = true): (node: T | null) => void {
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
    let raf = 0;
    let animate = false;
    let cancelIdle: (() => void) | null = null;

    const io: IntersectionObserver | null = typeof IntersectionObserver === 'undefined'
      ? null
      : new IntersectionObserver(
          (entries: IntersectionObserverEntry[]) => {
            ioReady = true;
            const rootTop: number | undefined = entries[0]?.rootBounds?.top;
            const base: number | null = rootTop !== undefined ? rootTop - box.scrollTop : null;
            for (const entry of entries) {
              if (entry.isIntersecting) {
                visible.add(entry.target);
                if (base !== null) last.set(entry.target, entry.boundingClientRect.top - base);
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
      const scope = new Set<Element>(visible);
      for (const el of extraVisible) scope.add(el);
      return collectVisibleOffsets(box, els, { visible: scope });
    };

    const remeasure = (): void => {
      cancelIdle = null;
      lastEls = pick();
      syncObserved(lastEls);
      last = measure(lastEls);
    };
    const settle = (): void => {
      raf = 0;
      const els: Element[] = pick();
      if (sameOrder(lastEls, els)) {
        if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
        animate = false;
        return;
      }
      cancelIdle?.();
      cancelIdle = null;
      const newlyObserved: Element[] = syncObserved(els);
      const added: number = newlyObserved.length > 0
        ? newlyObserved.length
        : els.reduce((n: number, el: Element) => (last.has(el) ? n : n + 1), 0);
      const willAnimate: boolean = animate && flipAnimates(lastEls.length, added, bootQuiet() || heldStill());
      // 正在滑的可见节点先停下，量到的才是它真正的位置
      for (const el of (ioReady ? visible : els)) {
        for (const a of el.getAnimations()) if (a.id === ID) a.cancel();
      }
      // 批量展开（超过动画上限）不额外测量未上屏的新增节点，交给 IntersectionObserver 异步补齐可见集
      const now: Map<Element, number> = measure(els, willAnimate ? newlyObserved : undefined);
      if (willAnimate) {
        for (const { el, dy } of moves(last, now, Math.max(box.clientHeight, 400) * 1.5)) {
          const a: Animation = dy === null
            ? el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: MS, easing: 'ease-out' })
            : el.animate([{ transform: `translateY(${dy}px)` }, { transform: 'none' }], { duration: MS, easing: EASE });
          a.id = ID;
        }
      }
      animate = false;
      lastEls = els;
      last = now;
    };
    const later = (anim: boolean): void => {
      animate = animate || anim;
      if (!raf) raf = window.requestAnimationFrame(settle);
    };
    const mo = new MutationObserver(() => later(true));
    mo.observe(box, { childList: true, subtree: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
    });
    ro?.observe(box);
    return () => {
      mo.disconnect();
      ro?.disconnect();
      io?.disconnect();
      if (raf) window.cancelAnimationFrame(raf);
      cancelIdle?.();
    };
  }, [box, selector, enabled]);
  return setBox;
}
