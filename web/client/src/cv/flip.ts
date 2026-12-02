/** 列表里的东西挪位置时滑过去，不是一下跳过去（T1002 + T1173 holdStill）。 */
import { useEffect, useState } from 'react';

export const FLIP_MAX_ADDED = 8;
export const flipAnimates = (before: number, added: number, quiet: boolean): boolean => before > 0 && added <= FLIP_MAX_ADDED && !quiet;

const MS = 200;

/** 自己点的那一下引起的挪动（置顶、取消置顶：置顶区多一行、少一行，T1173）：这段时间里的变化只记新位置、不滑动；
 *  点的那一行由调用方留在鼠标底下（PinBits.tsx keepInPlace） */
let stillUntil = 0;
export function holdStill(ms: number): void {
  if (typeof performance !== 'undefined') stillUntil = Math.max(stillUntil, performance.now() + ms);
}
const heldStill = (): boolean => typeof performance !== 'undefined' && performance.now() < stillUntil;
const bootTime = typeof performance !== 'undefined' ? performance.now() : 0;
const bootQuiet = (): boolean => typeof performance !== 'undefined' && performance.now() - bootTime < 1200;

function whenIdle(fn: () => void, timeout = 1000): () => void {
  if (typeof window !== 'undefined' && 'requestIdleCallback' in window) {
    const id = window.requestIdleCallback(fn, { timeout });
    return () => window.cancelIdleCallback(id);
  }
  const id = setTimeout(fn, 120);
  return () => clearTimeout(id);
}

const EASE = 'cubic-bezier(.22,1,.36,1)';
const ID = 'cv-flip';

function offsets(box: HTMLElement, els: Element[]): Map<Element, number> {
  const base: number = box.getBoundingClientRect().top - box.scrollTop;
  const out = new Map<Element, number>();
  for (const el of els) out.set(el, el.getBoundingClientRect().top - base);
  return out;
}

export function moves(before: Map<Element, number>, after: Map<Element, number>, limit: number): { el: Element; dy: number | null }[] {
  const out: { el: Element; dy: number | null }[] = [];
  for (const [el, y] of after) {
    const was: number | undefined = before.get(el);
    if (was === undefined) out.push({ el, dy: null });
    else if (Math.abs(was - y) >= 2 && Math.abs(was - y) <= limit) out.push({ el, dy: was - y });
  }
  return out;
}

export function sameOrder(a: readonly unknown[], b: readonly unknown[]): boolean {
  return a.length === b.length && a.every((x: unknown, i: number) => x === b[i]);
}

export function useFlip<T extends HTMLElement>(selector: string, enabled = true): (node: T | null) => void {
  const [box, setBox] = useState<T | null>(null);
  useEffect(() => {
    if (!enabled || !box || typeof MutationObserver === 'undefined' || typeof box.animate !== 'function') return undefined;
    const still: boolean = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    if (still) return undefined;
    const pick = (): Element[] => [...box.querySelectorAll(selector)];
    let lastEls: Element[] = pick();
    let last: Map<Element, number> = offsets(box, lastEls);
    let raf = 0;
    let animate = false;
    let cancelIdle: (() => void) | null = null;
    const remeasure = (): void => {
      cancelIdle = null;
      lastEls = pick();
      last = offsets(box, lastEls);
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
      for (const el of els) for (const a of el.getAnimations()) if (a.id === ID) a.cancel();
      const now: Map<Element, number> = offsets(box, els);
      const added: number = els.reduce((n: number, el: Element) => (last.has(el) ? n : n + 1), 0);
      if (animate && flipAnimates(lastEls.length, added, bootQuiet() || heldStill())) {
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
    mo.observe(box, { childList: true, subtree: true, characterData: true });
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (!cancelIdle) cancelIdle = whenIdle(remeasure, 1000);
    });
    ro?.observe(box);
    return () => {
      mo.disconnect();
      ro?.disconnect();
      if (raf) window.cancelAnimationFrame(raf);
      cancelIdle?.();
    };
  }, [box, selector, enabled]);
  return setBox;
}
