/**
 * 这次构建的时刻写进页面：`<meta name="covey-web-build" content="<毫秒>">`（shared/webBuild.ts）。服务端从它带的 index.html 读同一个数，
 * 页面拿自己的和它比，认出发版之前打开、没刷新的旧页面。妙搭和自托管两份构建配置都用它。
 * 部署脚本在构建前写了 shared/build-meta.json 时，再写一个 `<meta name="covey-web-rev" content="<核心提交>">`（v91，web_rev）。
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import type { Plugin } from 'vite';
import { WEB_BUILD_META, WEB_REV_FILE, WEB_REV_META, revOf } from './shared/webBuild';

/** 部署脚本写的构建提交（web/deploy/miaoda/deploy.py、web/deploy/selfhost/build.sh）；没有这个文件或写得不对是空串 */
export function buildRev(dir: string = process.cwd()): string {
  try {
    const meta: unknown = JSON.parse(readFileSync(join(dir, WEB_REV_FILE), 'utf8'));
    return meta && typeof meta === 'object' ? revOf((meta as Record<string, unknown>).web_rev) : '';
  } catch {
    return '';
  }
}

export function webBuildMeta(at: number = Date.now(), rev: string = buildRev()): Plugin {
  const tags = [{ tag: 'meta', attrs: { name: WEB_BUILD_META, content: String(at) }, injectTo: 'head' as const }];
  if (rev) tags.push({ tag: 'meta', attrs: { name: WEB_REV_META, content: rev }, injectTo: 'head' as const });
  return {
    name: 'covey-web-build',
    transformIndexHtml: () => tags,
  };
}
