/**
 * 旧样式表整个包进 @layer legacy（手机端重构第 1 批；层的先后见 client/src/cv/layers.css，说明见 docs/ui.md 样式分层与设计令牌）。
 *
 * cv/ 下五十多份样式表都没写 @layer。没进层的样式压过所有层，新写的手机样式就算放进 @layer phone 也压不过它们，
 * 只能接着靠 .cv.cv 叠权重。逐个文件手包改动太大，所以在构建时按名单整个包：文件里的东西原样挪进一个 @layer legacy{}，
 * 先后、@media、嵌套写法和 @keyframes 都不动。旧样式彼此之间谁压谁不变；legacy 排在 Tailwind 的底层（base、components）
 * 后面、utilities 前面（layers.css）：工具类压得过旧样式表，旧样式表压得过 Tailwind 的 reset。!important 那边层越靠前越强。
 *
 * - 名单只减不增：哪个文件改写成自己声明 @layer，就从 LEGACY 里删掉它。新样式表不进名单，自己写 @layer。
 * - 名单里的文件自己写了 @layer 就报错：包进 legacy 会变成 legacy 下面的子层，先后就乱了。
 * - @charset、@import、@namespace 只能写在文件最外层，留在外面。
 * - web/scripts/phone-rules.test.mjs 数“没进层的规则”时也先这样包一遍，量的是浏览器拿到的样子。
 */
'use strict';

const path = require('node:path');

const SRC = path.resolve(__dirname, '..', 'client', 'src');

/** 包进 legacy 的旧样式表（相对 client/src） */
const LEGACY = Object.freeze([
  'cv/boardrail.css', 'cv/brief.css',
  'cv/composer.css',
  'cv/images.css', 'cv/jumprail.css', 'cv/launch.css', 'cv/look.gen.css',
  'cv/mproj.css',
  'cv/panes.css', 'cv/projectmenu.css', 'cv/projects.css', 'cv/queuedBubbles.css',
  'cv/rail.css', 'cv/recover.css', 'cv/rich.css',
  'cv/room.css', 'cv/search.css',
  'cv/table.css',
  'cv/unread.css',
  'cv/webops.css',
]);
const LEGACY_SET = new Set(LEGACY);
const OUTSIDE = new Set(['charset', 'import', 'namespace']);

/** 构建给的文件路径（可能带 ?query）→ 名单里的名字（cv/x.css），不在名单里是 null */
function legacyName(file) {
  if (!file) return null;
  const rel = path.relative(SRC, file.split('?')[0]).split(path.sep).join('/');
  return LEGACY_SET.has(rel) ? rel : null;
}

/** 把 root 里的东西原样挪进一个 @layer legacy{}，放在 @charset、@import、@namespace 后面；空文件不动 */
function wrapLegacy(root, AtRule, name) {
  root.walkAtRules('layer', (at) => {
    throw at.error(`${name} 在 wrap-legacy-layer.cjs 的旧样式表名单里，不能自己写 @layer：分好层以后把它从名单里删掉`);
  });
  const inside = root.nodes.filter((node) => !(node.type === 'atrule' && OUTSIDE.has(node.name)));
  if (!inside.length) return root;
  const layer = new AtRule({ name: 'layer', params: 'legacy', source: root.source });
  root.append(layer);
  for (const node of inside) layer.append(node);
  return root;
}

/** @type {import('postcss').PluginCreator<void>} */
const wrapLegacyLayer = () => ({
  postcssPlugin: 'covey-wrap-legacy-layer',
  OnceExit(root, { AtRule, result }) {
    const name = legacyName(result.opts.from || root.source?.input.file);
    if (name) wrapLegacy(root, AtRule, name);
  },
});
wrapLegacyLayer.postcss = true;

module.exports = wrapLegacyLayer;
module.exports.LEGACY = LEGACY;
module.exports.legacyName = legacyName;
module.exports.wrapLegacy = wrapLegacy;
