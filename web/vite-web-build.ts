/**
 * 这次构建的时刻写进页面：`<meta name="covey-web-build" content="<毫秒>">`（shared/webBuild.ts）。服务端从它带的 index.html 读同一个数，
 * 页面拿自己的和它比，认出发版之前打开、没刷新的旧页面。妙搭和自托管两份构建配置都用它。
 *
 * `coveyBrandHead` 只用于妙搭构建：妙搭预设的 `ogMetaPlugin` 会在构建期删掉模板里的 `<link rel="icon">` 并改成 `{{appAvatar}}`，
 * 也会把 `<title>` 改成 `{{appName}}`；这里在 `order: 'post'` 阶段把 Covey 自己的蓝紫圆角图标与全名还原回首屏 HTML。
 */
import type { Plugin } from 'vite';
import { APP_FULL_NAME } from './shared/brand';
import { WEB_BUILD_META } from './shared/webBuild';

const COVEY_FAVICON_TAGS =
  '  <link rel="icon" type="image/svg+xml" href="{{publicBase}}/favicon.svg">\n' +
  '  <link rel="icon" type="image/png" sizes="192x192" href="{{publicBase}}/icon-192.png">\n';

export function restoreCoveyHeadHtml(html: string): string {
  let result = html.replace(/<link\s+[^>]*rel=["']?(?:icon|shortcut icon)["']?[^>]*>\s*/giu, '');
  if (/<title>[^<]*<\/title>/iu.test(result)) {
    result = result.replace(/<title>[^<]*<\/title>/giu, `<title>${APP_FULL_NAME}</title>`);
  }
  return result.replace(/<\/head>/iu, `${COVEY_FAVICON_TAGS}</head>`);
}

export function webBuildMeta(at: number = Date.now()): Plugin {
  return {
    name: 'covey-web-build',
    transformIndexHtml: () => [{ tag: 'meta', attrs: { name: WEB_BUILD_META, content: String(at) }, injectTo: 'head' }],
  };
}

export function coveyBrandHead(): Plugin {
  return {
    name: 'covey-brand-head',
    transformIndexHtml: {
      order: 'post',
      handler: restoreCoveyHeadHtml,
    },
  };
}
