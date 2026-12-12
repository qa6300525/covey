/**
 * 稳定的第三方分块（T1081）：React 和路由、编辑器（TipTap）、Markdown 渲染各一块。页面代码改了、发新版时这几块的文件名（hash）不变，
 * 浏览器缓存接着用，不用重下；编辑器那块只有用到富文本时才下载。妙搭（vite.config.ts）和自托管（vite.selfhost.config.ts）两份构建都用它。
 * 这个文件不导入任何妙搭的包：自托管构建从这里取规则，不会把妙搭预设带进来。
 */
export const VENDOR: readonly [string, RegExp][] = [
  ['vendor-react', /[\\/]node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom|@tanstack[\\/]react-query|@tanstack[\\/]query-core|zustand|use-sync-external-store)[\\/]/u],
  ['vendor-tiptap', /[\\/]node_modules[\\/](@tiptap[\\/][^\\/]+|prosemirror-[^\\/]+|orderedmap|rope-sequence|w3c-keyname|linkifyjs|marked)[\\/]/u],
  ['vendor-markdown', /[\\/]node_modules[\\/](react-markdown|remark-[^\\/]+|unified|micromark[^\\/]*|mdast-[^\\/]+|hast-[^\\/]+|unist-[^\\/]+|vfile[^\\/]*|property-information|space-separated-tokens|comma-separated-tokens|decode-named-character-reference|character-entities[^\\/]*|html-url-attributes|devlop|bail|trough|is-plain-obj|ccount|zwitch|longest-streak|markdown-table|estree-util-[^\\/]+|style-to-js|style-to-object|inline-style-parser|trim-lines|extend)[\\/]/u],
  ['vendor-echarts', /[\\/]node_modules[\\/](echarts|zrender)[\\/]/u],
];

/** 一个模块进哪个稳定分块（manualChunks 用）；不属于这几块是 undefined，交给打包器自己分 */
export const vendorChunk = (id: string): string | undefined => VENDOR.find(([, re]) => re.test(id))?.[0];
