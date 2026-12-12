/**
 * 这个服务带的网页是哪一版（shared/webBuild.ts）：启动时从它要渲染的 index.html 读出构建时刻，快照和发件的响应带在头里，
 * 页面拿来认出自己是不是没刷新的旧页面；旧页面发来的话（say）在这里拦下。读不到（开发环境、加标记之前的构建）是 0，什么都不做。
 *
 * v92：同一份 index.html 里的构建提交（web_rev），和最近还在取快照的旧构建标签页（页面取快照时带自己的构建时刻），
 * 在 /sync 的应答里告诉 Covey（pageVersion），Covey 认出网页没跟上 Bridge、或者还开着没刷新的旧页面（core/delivery_pipeline.py）。
 */
import { readFileSync } from 'fs';
import type { Response } from 'express';
import { WEB_BUILD_HEADER, buildOf, buildOfHtml, revOfHtml } from '@shared/webBuild';

let served = 0;
let servedRev = '';

/** 旧构建的标签页多久没来取快照就不算了（毫秒；看着的页面几秒取一次，刷新以后它很快就不算了）；最多记几个不同的构建 */
export const TAB_SEEN_MS = 3 * 60 * 1000;
export const TAB_BUILDS_MAX = 16;
/** 构建时刻 → 最近一次带着它来取快照的时刻（毫秒） */
const tabs = new Map<number, number>();

/** 启动时调一次：妙搭是 dist/client/index.html，自托管是静态目录里的 index.html */
export function loadServedBuild(indexHtml: string): number {
  try {
    const html: string = readFileSync(indexHtml, 'utf8');
    served = buildOfHtml(html);
    servedRev = revOfHtml(html);
  } catch {
    served = 0;
    servedRev = '';
  }
  return served;
}

export const servedBuild = (): number => served;

/** 响应带上这一版的构建时刻（没有就不带） */
export function stampBuild(res: Response): void {
  if (served) res.setHeader(WEB_BUILD_HEADER, String(served));
}

/** 页面取快照时带来的构建时刻（请求头）记下来：比这一版旧的就是没刷新的旧标签页 */
export function noteTab(header: unknown, now: number = Date.now()): void {
  const build: number = buildOf(header);
  if (!build) return;
  tabs.delete(build);
  tabs.set(build, now);
  while (tabs.size > TAB_BUILDS_MAX) tabs.delete(tabs.keys().next().value as number);
}

/** 最近 TAB_SEEN_MS 里来过、比这一版旧的构建有几个（数的是旧版本，不是标签页；这一版自己没有标记时不比，是 0） */
export function staleTabs(now: number = Date.now()): number {
  let n = 0;
  for (const [build, at] of tabs) {
    if (now - at > TAB_SEEN_MS) tabs.delete(build);
    else if (served && build < served) n += 1;
  }
  return n;
}

/** /sync 应答里告诉 Covey 的：构建提交、构建时刻、还开着的旧构建标签页数（v92） */
export function pageVersion(now: number = Date.now()): { web_rev: string; web_build: number; stale_tabs: number } {
  return { web_rev: servedRev, web_build: served, stale_tabs: staleTabs(now) };
}
