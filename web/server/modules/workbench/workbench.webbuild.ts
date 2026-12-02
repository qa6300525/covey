/**
 * 这个服务带的网页是哪一版（shared/webBuild.ts）：启动时从它要渲染的 index.html 读出构建时刻，快照和发件的响应带在头里，
 * 页面拿来认出自己是不是没刷新的旧页面；旧页面发来的话（say）在这里拦下。读不到（开发环境、加标记之前的构建）是 0，什么都不做。
 */
import { readFileSync } from 'fs';
import type { Response } from 'express';
import { WEB_BUILD_HEADER, buildOfHtml } from '@shared/webBuild';

let served = 0;

/** 启动时调一次：妙搭是 dist/client/index.html，自托管是静态目录里的 index.html */
export function loadServedBuild(indexHtml: string): number {
  try {
    served = buildOfHtml(readFileSync(indexHtml, 'utf8'));
  } catch {
    served = 0;
  }
  return served;
}

export const servedBuild = (): number => served;

/** 响应带上这一版的构建时刻（没有就不带） */
export function stampBuild(res: Response): void {
  if (served) res.setHeader(WEB_BUILD_HEADER, String(served));
}
