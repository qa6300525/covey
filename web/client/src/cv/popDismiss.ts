/**
 * 浮层开着时的收起和焦点（useFloatingPop、笔记栏浮层与内部弹层共用）：点外面、按 Esc 逐层收起，浮层里按 Tab 不出去。
 * 只碰 document 和传进来的元素，不依赖 React，单测用假 document 跑（scripts/desktop-v3.test.mjs、scripts/note-esc.test.mjs）。
 */
import type { RefObject } from 'react';

interface EscapeLayer {
  doc: Document;
  isActive: () => boolean;
}

const escStack: EscapeLayer[] = [];

function isTopActiveLayer(target: EscapeLayer): boolean {
  for (let i = escStack.length - 1; i >= 0; i -= 1) {
    const layer = escStack[i];
    if (layer.doc !== target.doc || !layer.isActive()) continue;
    return layer === target;
  }
  return false;
}

/**
 * 在 document 冒泡阶段登记一层 Esc 收起回调（按打开先后 LIFO 栈处理，每次 Esc 只收最上层活跃弹层）：
 * - 先检查 defaultPrevented、输入法组字（isComposing / keyCode === 229），不抢输入框内候选词与 React 内层 onKeyDown；
 * - 命中后标记 preventDefault 并阻断继续冒泡到 window（防止外泄触发对话区双击 Esc 停止任务）。
 */
export function watchEscapeDismiss({
  onClose,
  paneFocused = true,
  isActive,
  stopPropagation = true,
}: {
  onClose: () => void;
  paneFocused?: boolean;
  isActive?: () => boolean;
  stopPropagation?: boolean;
}): () => void {
  if (typeof document === 'undefined') return () => undefined;
  const layer: EscapeLayer = {
    doc: document,
    isActive: isActive ?? (() => paneFocused),
  };
  escStack.push(layer);
  const esc = (e: KeyboardEvent): void => {
    if (e.key === 'Escape' && !e.defaultPrevented && !e.isComposing && e.keyCode !== 229 && isTopActiveLayer(layer)) {
      e.preventDefault();
      if (stopPropagation) e.stopPropagation();
      onClose();
    }
  };
  document.addEventListener('keydown', esc);
  return () => {
    const idx: number = escStack.indexOf(layer);
    if (idx >= 0) escStack.splice(idx, 1);
    document.removeEventListener('keydown', esc);
  };
}

/**
 * 浮层开着时挂在 document 上的两条，返回摘掉它们的函数：点浮层和触发钮以外的地方收起；按 Esc 经共享 LIFO 栈逐层收起。
 * Esc 收起时标记已处理（preventDefault）并阻断冒泡到 window：焦点不在浮层里（点了浮层里不能聚焦的字、Tab 出去了）时 Esc 只走到这里，
 * 后面只看 defaultPrevented 或挂在 window 上的 Esc 监听（比如对话区双击 Esc 停止）不会把同一下再算一次。组字时的 Esc 是取消候选词，不收；
 * 分屏时只有聚焦的窗格收。
 */
export function watchPopDismiss({ triggerRef, popRef, onClose, paneFocused, isActive, stopPropagation = true }: {
  triggerRef: RefObject<HTMLElement | null>;
  popRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  paneFocused: boolean;
  isActive?: () => boolean;
  stopPropagation?: boolean;
}): () => void {
  const away = (e: PointerEvent): void => {
    const target = e.target as Node | null;
    if (!target) return;
    if (triggerRef.current?.contains(target) || popRef.current?.contains(target)) return;
    onClose();
  };
  document.addEventListener('pointerdown', away, true);
  const offEsc = watchEscapeDismiss({ onClose, paneFocused, isActive, stopPropagation });
  return () => {
    document.removeEventListener('pointerdown', away, true);
    offEsc();
  };
}

/** 浮层里能用 Tab 走到的 */
const TABBABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * 浮层里按 Tab 不出去：在里面能聚焦的几处之间转圈（只有一处就留在它上面，焦点不在里面时拉回第一处），back 是 Shift+Tab。
 * 浮层里一处能聚焦的都没有时返回 false，交给调用方。
 */
export function keepTabInside(box: ParentNode | null, back: boolean): boolean {
  if (!box) return false;
  const items: HTMLElement[] = Array.from(box.querySelectorAll<HTMLElement>(TABBABLE)).filter((el: HTMLElement) => el.getClientRects().length > 0);
  if (!items.length) return false;
  const at: number = items.indexOf(document.activeElement as HTMLElement);
  const next: number = at < 0 ? (back ? items.length - 1 : 0) : (at + (back ? items.length - 1 : 1)) % items.length;
  items[next].focus();
  return true;
}
