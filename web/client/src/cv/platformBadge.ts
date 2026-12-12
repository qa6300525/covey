/** 平台浮标在不在及实际占底高度：托管平台在页面右下角悬浮的那颗胶囊（平台工具包画的，挂在 #root 下、不在 .cv 里）。
 *  用户在它的菜单里点“不再展示”以后，它从页面上整个卸掉，本机浏览器一直记着；换设备、换浏览器才会再出来。
 *
 *  只读：不碰平台自己的存储，也不为它抬高固定对话输入区（贴在右下角的固定按钮在自己那一行里往左让开）；
 *  同时量出浮标在视口底部的实际占高，供手机底部面板与无底栏滚动列表末尾在有浮标时让出右下角，
 *  点掉、隐藏浮标或自托管无浮标时立刻归零回收、不留多余空白。 */
import { useSyncExternalStore } from 'react';

/** 平台浮标的根节点：电脑上是 …-watermark，手机视口是 …-watermark-mobile */
export const BADGE_SELECTOR = '[data-custom-element$="-watermark"], [data-custom-element$="-watermark-mobile"]';

/** 查 #root 下的平台浮标节点（只扫非 .cv 宿主分支，避免触发整棵工作台 DOM 查询） */
export function badgeElementIn(root: ParentNode | null): Element | null {
  if (!root) return null;
  if ('children' in root && root.children) {
    const list = root.children;
    for (let i = 0; i < list.length; i += 1) {
      const child: Element = list[i];
      if (child.classList?.contains('cv')) continue;
      if (child.matches?.(BADGE_SELECTOR)) return child;
      const nested: Element | null = child.querySelector?.(BADGE_SELECTOR) ?? null;
      if (nested) return nested;
    }
    return null;
  }
  return root.querySelector(BADGE_SELECTOR);
}

/** #root 下现在有没有平台浮标（只扫非 .cv 宿主分支，避免触发整棵工作台 DOM 查询） */
export function badgeIn(root: ParentNode | null): boolean {
  return badgeElementIn(root) !== null;
}

/** 计算平台浮标自视口底边向上实际占据的像素高度（含距底外边距）；不可见或未排版时返回 0 */
export function measureBadgeInset(el: Element | null, viewportHeight: number): number {
  if (!el || !Number.isFinite(viewportHeight) || viewportHeight <= 0) return 0;
  if (typeof el.getBoundingClientRect !== 'function') return 0;
  const r: DOMRect = el.getBoundingClientRect();
  if (!(r.width > 0 && r.height > 0) || r.top >= viewportHeight) return 0;
  const raw: number = Math.ceil(Math.max(0, viewportHeight - r.top));
  const cap: number = Math.max(0, Math.floor(viewportHeight * 0.4));
  return Math.min(raw, cap);
}

/** 计算平台浮标存在状态与占底高度：节点隐藏或量不到可见尺寸时按“不在”处理，避免回落多留空白 */
export function badgeStateOf(el: Element | null, viewportHeight: number): { on: boolean; inset: number } {
  const inset: number = measureBadgeInset(el, viewportHeight);
  return inset > 0 ? { on: true, inset } : { on: false, inset: 0 };
}

interface BadgeState {
  on: boolean;
  inset: number;
}

let badgeState: BadgeState = { on: false, inset: 0 };
const badgeSubs = new Set<() => void>();
let badgeObserver: MutationObserver | null = null;
const siblingObservers = new Map<Element, MutationObserver>();
let badgeResizeObserver: ResizeObserver | null = null;
let observedBadgeEl: Element | null = null;

function readBadgeState(): BadgeState {
  if (typeof document === 'undefined') return { on: false, inset: 0 };
  const el: Element | null = badgeElementIn(document.getElementById('root'));
  const vh: number = typeof window !== 'undefined' ? window.innerHeight : 0;
  return badgeStateOf(el, vh);
}

function syncBadgeResizeObserver(el: Element | null): void {
  if (observedBadgeEl === el) return;
  if (badgeResizeObserver && observedBadgeEl) badgeResizeObserver.unobserve(observedBadgeEl);
  observedBadgeEl = el;
  if (!el || typeof ResizeObserver === 'undefined') return;
  if (!badgeResizeObserver) badgeResizeObserver = new ResizeObserver(syncBadge);
  badgeResizeObserver.observe(el);
}

function syncBadge(): void {
  const el: Element | null = typeof document === 'undefined' ? null : badgeElementIn(document.getElementById('root'));
  syncBadgeResizeObserver(el);
  const vh: number = typeof window !== 'undefined' ? window.innerHeight : 0;
  const next: BadgeState = badgeStateOf(el, vh);
  if (next.on === badgeState.on && next.inset === badgeState.inset) return;
  badgeState = next;
  badgeSubs.forEach((fn: () => void) => fn());
}

/** 仅对 #root 下的非 .cv 宿主子节点挂 subtree 监听，彻底隔离 .cv 内部虚拟列表/对话高频 DOM 变更 */
function syncSiblingObservers(root: HTMLElement): void {
  const keep = new Set<Element>();
  for (let i = 0; i < root.children.length; i += 1) {
    const child: Element = root.children[i];
    if (child.classList.contains('cv')) continue;
    keep.add(child);
    if (!siblingObservers.has(child)) {
      const ob = new MutationObserver(syncBadge);
      ob.observe(child, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
      siblingObservers.set(child, ob);
    }
  }
  for (const [el, ob] of siblingObservers) {
    if (!keep.has(el)) {
      ob.disconnect();
      siblingObservers.delete(el);
    }
  }
}

function subscribeBadge(cb: () => void): () => void {
  badgeSubs.add(cb);
  if (badgeSubs.size === 1 && typeof document !== 'undefined') {
    badgeState = readBadgeState();
    const root: HTMLElement | null = document.getElementById('root');
    if (root) {
      syncBadgeResizeObserver(badgeElementIn(root));
      if (typeof MutationObserver !== 'undefined') {
        syncSiblingObservers(root);
        badgeObserver = new MutationObserver(() => {
          syncSiblingObservers(root);
          syncBadge();
        });
        badgeObserver.observe(root, { childList: true, subtree: false });
      }
    }
    if (typeof window !== 'undefined') window.addEventListener('resize', syncBadge);
  }
  return () => {
    badgeSubs.delete(cb);
    if (badgeSubs.size === 0) {
      badgeObserver?.disconnect();
      badgeObserver = null;
      for (const ob of siblingObservers.values()) ob.disconnect();
      siblingObservers.clear();
      badgeResizeObserver?.disconnect();
      badgeResizeObserver = null;
      observedBadgeEl = null;
      if (typeof window !== 'undefined') window.removeEventListener('resize', syncBadge);
    }
  };
}

/** 平台浮标在不在（全站共享单个 MutationObserver，Shell 与 Composer 同源零重复监听） */
export function useBadgeOn(): boolean {
  return useSyncExternalStore(subscribeBadge, () => badgeState.on, () => false);
}

/** 平台浮标自视口底边向上占据的实测像素高度（无浮标或未排版时为 0） */
export function useBadgeInset(): number {
  return useSyncExternalStore(subscribeBadge, () => badgeState.inset, () => 0);
}
