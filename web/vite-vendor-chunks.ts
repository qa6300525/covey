/**
 * 稳定的第三方 vendor 分块（UI-A1）：
 * 将高频复用的 React 生态、Markdown 解析链、语法高亮（highlight.js）与富文本编辑器（TipTap/ProseMirror）
 * 拆为 4 个独立 chunk（并预留 ECharts 分块规则）。业务代码变更发版时这几块哈希不变，浏览器缓存直接命中；
 * highlight.js 与 TipTap 保持按需异步加载，不膨胀首屏入口包。
 * 不导入任何妙搭平台包，供妙搭（vite.config.ts）和自托管（vite.selfhost.config.ts）共用。
 */
export const VENDOR: readonly [string, RegExp][] = [
  [
    'vendor-react',
    /[\\/]node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom|@tanstack[\\/]react-query|@tanstack[\\/]query-core|zustand|use-sync-external-store)[\\/]/u,
  ],
  [
    'vendor-markdown',
    /[\\/]node_modules[\\/](react-markdown|remark-[^\\/]+|unified|micromark[^\\/]*|mdast-[^\\/]+|hast-[^\\/]+|unist-[^\\/]+|vfile[^\\/]*|property-information|space-separated-tokens|comma-separated-tokens|decode-named-character-reference|character-entities[^\\/]*|html-url-attributes|devlop|bail|trough|is-plain-obj|ccount|zwitch|longest-streak|markdown-table|estree-util-[^\\/]+|style-to-js|style-to-object|inline-style-parser|trim-lines|extend)[\\/]/u,
  ],
  ['vendor-syntax', /[\\/]node_modules[\\/]highlight\.js[\\/]/u],
  [
    'vendor-tiptap',
    /[\\/]node_modules[\\/](@tiptap[\\/][^\\/]+|prosemirror-[^\\/]+|orderedmap|rope-sequence|w3c-keyname|linkifyjs|marked)[\\/]/u,
  ],
  ['vendor-echarts', /[\\/]node_modules[\\/](echarts|zrender)[\\/]/u],
  ['vendor-xterm', /[\\/]node_modules[\\/]@xterm[\\/]/u],
];

/** 返回模块所属的稳定 vendor chunk 名称；业务代码与其它零散依赖返回 undefined，交给打包器自行拆分 */
export const vendorChunk = (id: string): string | undefined => VENDOR.find(([, re]) => re.test(id))?.[0];
