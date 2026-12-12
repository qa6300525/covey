/**
 * 每张样式表最前面都写上 layers.css 那句 @layer 声明（PostCSS 插件，postcss.config.js 里放在最后；说明见 docs/ui.md 样式分层与设计令牌）。
 *
 * 浏览器按“第一次出现”排 @layer 的先后：页面上哪张样式表先写到哪一层，哪一层就排在前面。托管那份构建把旧样式表拆进了好几个分块，
 * index.html 里 memoryCenter 那块的 <link> 排在主样式表前面，它一开头就是 @layer legacy{…}：legacy 成了最底下的一层，
 * 被 Tailwind base 层的 *{margin:0;padding:0} 压住，整站的内边距、外边距都没了（自托管只有一张样式表，没出事）。
 *
 * - 每张样式表开头都是同一句完整的声明，哪张先挂上来（index.html 里 <link> 的先后、以后懒加载的分块）层的先后都一样；
 *   同一张里重复的声明不改先后，压缩时会去掉。声明进了文件内容，改了层序分块的文件名也跟着变，不会读到缓存里的旧顺序。
 * - 不写进 index.html：托管构建最后用 clean-css 压 HTML，它不认 @layer，会把整段 <style> 清空。
 * - 放在 wrap-legacy-layer.cjs 后面：先把旧样式表包进 legacy，声明留在包外面。
 * - 构建完照浏览器的规矩核一遍在 vite-layer-order.ts。
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');

const LAYERS_CSS = path.resolve(__dirname, '..', 'client', 'src', 'cv', 'layers.css');

/** layers.css 里那句 `@layer a, b, …;` 的层名 */
function layerNames(css) {
  const m = /@layer\s+([\w-]+(?:\s*,\s*[\w-]+)+)\s*;/u.exec(css);
  if (!m) throw new Error('layers.css 里没有找到 @layer a, b, …; 那句声明');
  return m[1].split(',').map((s) => s.trim());
}

const NAMES = Object.freeze(layerNames(fs.readFileSync(LAYERS_CSS, 'utf8')));

/** 判断是否为 HTML 内联 <style>（Vite 传入 index.html?html-proxy&inline-css&index=0.css 等）：
 *  托管构建末段 clean-css 不认 @layer，会把声明与紧跟其后的规则（如 .boot-ph）一并丢弃。 */
function isHtmlInlineCss(file) {
  return typeof file === 'string' && (/\.html(?:[?#]|$)/iu.test(file) || /[?&](?:html-proxy|inline-css)\b/iu.test(file));
}

/** @type {import('postcss').PluginCreator<void>} */
const layerOrder = () => ({
  postcssPlugin: 'covey-layer-order',
  OnceExit(root, { AtRule, result }) {
    const file = result.opts.from || root.source?.input.file;
    if (isHtmlInlineCss(file)) return;
    const at = new AtRule({ name: 'layer', params: NAMES.join(', ') });
    const first = root.first;
    if (first && first.type === 'atrule' && first.name === 'charset') first.after(at);
    else root.prepend(at);
  },
});
layerOrder.postcss = true;

module.exports = layerOrder;
module.exports.LAYERS_CSS = LAYERS_CSS;
module.exports.NAMES = NAMES;
module.exports.layerNames = layerNames;
module.exports.isHtmlInlineCss = isHtmlInlineCss;
