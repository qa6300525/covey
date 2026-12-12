/* 保活池里藏起来的页（lib/keepAlive.tsx 的 .kp-off，display:none）里，虚拟列表不量尺寸（lib/virtual.tsx 用，单测 scripts/virtual-hidden.test.mjs）。
 *
 * 藏起来的元素量出来都是 0：行高 0、滚动区 0×0。虚拟器当了真，看得见的范围越算越大，挂上新的一批行，新行量出来还是 0，
 * 再通知重画……一次切页里连着几十轮“量 → 通知重画 → 再量”。手机上话题列表一直挂在保活池里，从它切到别的页（话题、设置、专项），
 * 超过 React 50 层嵌套更新的上限，整页报 React #185（Maximum update depth exceeded）白屏。
 * 藏着的时候：行高沿用虚拟器里现有的（量过的或估计的），滚动区的 0×0 不报给虚拟器；露出来以后尺寸监听照常报真的尺寸。 */
import { measureElement, observeElementRect, type Virtualizer } from '@tanstack/react-virtual';

/** 元素现在有没有排版盒：自己或祖先 display:none 时没有 */
export const shown = (el: Element): boolean => el.getClientRects().length > 0;

/** 量一行的高度：藏着时沿用虚拟器里现有的高度，不当成 0 */
export function measureShown(el: Element, entry: ResizeObserverEntry | undefined, v: Virtualizer<HTMLElement, Element>): number {
  if (shown(el)) return measureElement(el, entry, v);
  const i: number = v.indexFromElement(el);
  return v.measurementsCache[i]?.size ?? v.options.estimateSize(i);
}

/** 看滚动区多大：藏着时的 0×0 不报 */
export function observeRectShown(v: Virtualizer<HTMLElement, Element>, cb: (rect: { width: number; height: number }) => void): void | (() => void) {
  return observeElementRect(v, (rect: { width: number; height: number }) => {
    if (!v.scrollElement || shown(v.scrollElement)) cb(rect);
  });
}
