/**
 * 这次构建的时刻写进页面：`<meta name="covey-web-build" content="<毫秒>">`（shared/webBuild.ts）。服务端从它带的 index.html 读同一个数，
 * 页面拿自己的和它比，认出发版之前打开、没刷新的旧页面。妙搭和自托管两份构建配置都用它。
 */
import type { Plugin } from 'vite';
import { WEB_BUILD_META } from './shared/webBuild';

export function webBuildMeta(at: number = Date.now()): Plugin {
  return {
    name: 'covey-web-build',
    transformIndexHtml: () => [{ tag: 'meta', attrs: { name: WEB_BUILD_META, content: String(at) }, injectTo: 'head' }],
  };
}
