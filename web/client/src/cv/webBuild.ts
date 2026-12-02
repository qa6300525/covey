/**
 * 这一页是不是发版之前打开、一直没刷新的旧页面（shared/webBuild.ts）。
 *
 * 页面自己的构建时刻写在页面的 meta 里；服务端在快照和发件的响应头里带它那一版的。服务端的更新，这一页就是旧的：
 * 飞书里的「工作台」标签能开一整天，发了新版它还按旧规则算话交给谁（12-01 修好对负责人说的话以后，那个标签上又交给了管家）。
 * 认出来以后：切到别处（页面看不见）时自动刷新，草稿存在本机、刷新不丢；看着的时候提示一次，可以马上刷新。发件时把自己的构建时刻带给服务端，
 * 旧页面发的话服务端拦下（workbench.controller.ts 的 outbox）。
 */
import { useSyncExternalStore } from 'react';
import { WEB_BUILD_HEADER, WEB_BUILD_META, behind, buildOf } from '@shared/webBuild';

let page = -1;
let served = 0;
const listeners = new Set<() => void>();

/** 这一页的构建时刻（页面 meta 里的，读一次）；没有标记是 0 */
export function pageBuild(): number {
  if (page < 0) page = typeof document === 'undefined' ? 0 : buildOf(document.querySelector(`meta[name="${WEB_BUILD_META}"]`)?.getAttribute('content'));
  return page;
}

/** 响应头里取服务端那一版的构建时刻（axios 的头名是小写的）：比记下的新才记 */
export function noteServed(headers: unknown): void {
  const h: Record<string, unknown> = headers && typeof headers === 'object' ? (headers as Record<string, unknown>) : {};
  const n: number = buildOf(h[WEB_BUILD_HEADER.toLowerCase()] ?? h[WEB_BUILD_HEADER]);
  if (n <= served) return;
  served = n;
  listeners.forEach((l: () => void) => l());
}

/** 发件请求带的头：这一页的构建时刻（没有标记就不带） */
export function buildHeader(): Record<string, string> {
  const n: number = pageBuild();
  return n > 0 ? { [WEB_BUILD_HEADER]: String(n) } : {};
}

/** 这一页比服务端的旧 */
export const isStale = (): boolean => behind(pageBuild(), served);

export function useStale(): boolean {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    isStale,
    () => false,
  );
}

/** 测试用：换掉记下的值 */
export function resetWebBuild(p = -1, s = 0): void {
  page = p;
  served = s;
}
