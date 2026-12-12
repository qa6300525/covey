/**
 * 构建后置插件：修复 Vite 在托管 CDN 模式下将 <link rel="manifest"> 重写到跨域 CDN 的问题，
 * 并统一补齐 crossorigin="use-credentials"，确保带登录态的站点（如妙搭 SSO 与自托管鉴权）能拉取同源清单。
 */
import type { Plugin } from 'vite';

const MANIFEST_LINK_RE = /<link\b[^>]*\brel=(?:"manifest"|'manifest'|manifest)(?:\s[^>]*)?>/iu;
const HOSTED_MANIFEST_TAG = '<link rel="manifest" href="{{#if manifestHref}}{{{manifestHref}}}{{else}}/manifest.webmanifest{{/if}}" crossorigin="use-credentials">';
const SELFHOST_MANIFEST_TAG = '<link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">';

/** 纯函数：改写构建产出 HTML 中的 manifest 标签（供插件与单测共用） */
export function rewriteManifestLinkInHtml(html: string, opts: { hosted: boolean }): string {
  const replacement: string = opts.hosted ? HOSTED_MANIFEST_TAG : SELFHOST_MANIFEST_TAG;
  if (MANIFEST_LINK_RE.test(html)) {
    return html.replace(MANIFEST_LINK_RE, replacement);
  }
  if (/<\/head>/iu.test(html)) {
    return html.replace(/<\/head>/iu, `  ${replacement}\n</head>`);
  }
  return html;
}

export function pwaManifestPlugin(opts: { hosted: boolean }): Plugin {
  return {
    name: 'covey-pwa-manifest',
    enforce: 'post',
    apply: 'build',
    transformIndexHtml: {
      order: 'post',
      handler(html: string): string {
        return rewriteManifestLinkInHtml(html, opts);
      },
    },
  };
}
