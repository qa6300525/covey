/**
 * 模态弹层背景锁定（引用计数）：Sheet / Modal / Lightbox 打开时给背景主容器（.cv > .app）设 inert 与 aria-hidden，
 * 防止 iOS 软键盘工具条串焦到背景输入框，也避免嵌套弹层关闭其中一层时把背景提前解锁。
 */
import { useEffect } from 'react';

export interface InertTarget {
  inert: boolean;
  setAttribute(name: string, value: string): void;
  removeAttribute(name: string): void;
}

export interface InertAcquireOptions {
  /** 桌面模态框自带焦点围栏时跳过整树 inert 切换，仅挂 aria-hidden，避免万级节点样式与无障碍树重算 */
  skipInert?: boolean;
}

export interface InertLockController {
  acquire(opts?: InertAcquireOptions): () => void;
  depth(): number;
}

/** 创建可单测的背景 inert 引用计数锁 */
export function createBackgroundInertLock(resolveTarget: () => InertTarget | null): InertLockController {
  let count = 0;
  let inertCount = 0;
  let lockedEl: InertTarget | null = null;

  const sync = (): void => {
    const wantAria: boolean = count > 0;
    const wantInert: boolean = inertCount > 0;
    const el: InertTarget | null = wantAria ? (lockedEl ?? resolveTarget()) : (lockedEl ?? resolveTarget());
    if (!el) return;
    if (el.inert !== wantInert) el.inert = wantInert;
    if (wantAria) {
      el.setAttribute('aria-hidden', 'true');
      lockedEl = el;
    } else {
      el.removeAttribute('aria-hidden');
      lockedEl = null;
    }
  };

  return {
    acquire(opts?: InertAcquireOptions): () => void {
      let released = false;
      const useInert: boolean = !opts?.skipInert;
      count += 1;
      if (useInert) inertCount += 1;
      sync();
      return (): void => {
        if (released) return;
        released = true;
        count = Math.max(0, count - 1);
        if (useInert) inertCount = Math.max(0, inertCount - 1);
        sync();
      };
    },
    depth: (): number => count,
  };
}

const defaultLock: InertLockController = createBackgroundInertLock(() => {
  if (typeof document === 'undefined') return null;
  return document.querySelector<HTMLElement>('.cv > .app');
});

/** 模态弹层打开期间锁定背景主容器，关闭或卸载时自动释放 */
export function useBackgroundInert(active: boolean, opts?: InertAcquireOptions): void {
  const skipInert: boolean = Boolean(opts?.skipInert);
  useEffect(() => {
    if (!active) return undefined;
    return defaultLock.acquire(skipInert ? { skipInert: true } : undefined);
  }, [active, skipInert]);
}
