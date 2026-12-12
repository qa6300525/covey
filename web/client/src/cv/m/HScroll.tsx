/** 显式的横滑框（手机端重构第 2 批，cv/m/ 原语之一）：代码块、宽表格、筛选条、日期条这类本来就要横着滑的东西放进来。
 *
 * - 标 data-hscroll：手机矩阵的越界探针只放过它，别处能横着滚就报。
 * - 两头还有藏着的内容时那一头渐隐（gesture.ts 的 hscrollFade），一眼看得出还能滑；滑到头就不隐。
 * - 横向滑到头不把手势传给外层（不会带着整页或飞书的左右返回手势走）。
 * 样式在 primitives.css 的 HScroll 一节。 */
import React, { useCallback, useEffect, useRef } from 'react';
import { hscrollFade } from './gesture';

// 模块级单共享 ResizeObserver：所有横滑框共用 1 个观测器，并在同一 rAF 批处理里先读后写 data-fade，杜绝读写交替布局抖动
const targetToHost = new WeakMap<Element, HTMLDivElement>();
const hostFirstChild = new WeakMap<HTMLDivElement, Element | null>();
const pendingHosts = new Set<HTMLDivElement>();
let sharedRo: ResizeObserver | null = null;
let observedHostCount = 0;
let flushRaf = 0;

function flushHScrollFades(): void {
  flushRaf = 0;
  if (!pendingHosts.size) return;
  const batch: HTMLDivElement[] = Array.from(pendingHosts);
  pendingHosts.clear();
  // 先批量读尺寸
  const writes: [HTMLDivElement, string][] = [];
  for (const el of batch) {
    if (!el.isConnected || el.clientWidth <= 0) continue;
    const f = hscrollFade(el.scrollLeft, el.clientWidth, el.scrollWidth);
    const next: string = `${f.start ? 'start' : ''}${f.start && f.end ? ' ' : ''}${f.end ? 'end' : ''}`;
    if (el.dataset.fade !== next) writes.push([el, next]);
  }
  // 再批量写属性
  for (const [el, next] of writes) {
    el.dataset.fade = next;
  }
}

function scheduleHScrollFade(el: HTMLDivElement): void {
  pendingHosts.add(el);
  if (flushRaf || typeof window === 'undefined') return;
  flushRaf = window.requestAnimationFrame(flushHScrollFades);
}

/** 当前模块级共享 ResizeObserver 实例数（0 或 1） */
export function hscrollObserverCount(): number {
  return sharedRo ? 1 : 0;
}

/** 将一个 HScroll 容器及其首子元素注册到模块级共享 ResizeObserver，返回清理函数 */
export function observeHScroll(el: HTMLDivElement): () => void {
  if (typeof ResizeObserver !== 'undefined') {
    if (!sharedRo) {
      sharedRo = new ResizeObserver((entries: ResizeObserverEntry[]) => {
        for (const entry of entries) {
          const host: HTMLDivElement | undefined = targetToHost.get(entry.target);
          if (host) scheduleHScrollFade(host);
        }
      });
    }
    targetToHost.set(el, el);
    sharedRo.observe(el);
    const child: Element | null = el.firstElementChild;
    hostFirstChild.set(el, child);
    if (child) {
      targetToHost.set(child, el);
      sharedRo.observe(child);
    }
    observedHostCount += 1;
  }
  scheduleHScrollFade(el);
  return () => {
    pendingHosts.delete(el);
    if (sharedRo) {
      sharedRo.unobserve(el);
      const child: Element | null = hostFirstChild.get(el) ?? null;
      if (child) sharedRo.unobserve(child);
      hostFirstChild.delete(el);
      observedHostCount = Math.max(0, observedHostCount - 1);
      if (observedHostCount === 0) {
        sharedRo.disconnect();
        sharedRo = null;
        if (flushRaf && typeof window !== 'undefined') {
          window.cancelAnimationFrame(flushRaf);
          flushRaf = 0;
        }
      }
    }
  };
}

export const HScroll: React.FC<{
  className?: string;
  /** 读屏念的名字（这块横滑的是什么） */
  label?: string;
  children: React.ReactNode;
}> = React.memo(function HScroll({ className, label, children }) {
  const ref = useRef<HTMLDivElement | null>(null);
  // 渐隐只写在元素的属性上（data-fade），不进 React 状态：滑动时不重画里面的内容，按帧合批先读后写
  const mark = useCallback((): void => {
    const el: HTMLDivElement | null = ref.current;
    if (el) scheduleHScrollFade(el);
  }, []);
  useEffect(() => {
    const el: HTMLDivElement | null = ref.current;
    if (!el) return undefined;
    return observeHScroll(el);
  }, []);
  return (
    <div className={`m-hs${className ? ` ${className}` : ''}`} data-hscroll="" ref={ref} onScroll={mark} role={label ? 'region' : undefined} aria-label={label}>
      {children}
    </div>
  );
});
