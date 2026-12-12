/**
 * 第三方依赖未进层样式收口（PostCSS 插件，postcss.config.js 里放在 wrap-legacy-layer.cjs 之后、layer-order.cjs 之前）：
 *
 * 托管构建引入的平台组件包（如 @lark-apaas/client-toolkit 的 AppContainer/sonner.css）及其他 node_modules 样式可能带有
 * 未包裹在 @layer 里的顶层规则；在浏览器层叠模型中，未进层规则永远压过所有 @layer（包括 @layer ui/phone/state）。
 * 本插件只作用于 node_modules/ 下的样式表：
 * - 已写在 @layer 里的块原样保留（不破坏 Tailwind / antd / toolkit 自带的 @layer base、@layer antd 等）；
 * - 只能留在顶层的 @charset、@import、@namespace、@font-face、@keyframes、@property 原样保留；
 * - 其余顶层未进层规则（以及直接包着未进层规则的 @media/@supports）统一包进 @layer components{}，
 *   让组件库样式落在受控层级中，绝不击穿工作台的 ui / desktop / phone / state 各层。
 */
'use strict';

const KEEP_TOP_AT = new Set(['charset', 'import', 'namespace', 'layer', 'font-face', 'property']);

const isVendorFile = (file) => typeof file === 'string' && /(?:^|[\\/])node_modules[\\/]/u.test(file.split('?')[0]);
const isKeyframes = (node) => node.type === 'atrule' && /keyframes$/u.test(node.name);
const keepTopLevel = (node) => node.type === 'comment' || (node.type === 'atrule' && (KEEP_TOP_AT.has(node.name) || isKeyframes(node)));

/** 检查一个 at-rule（如 @media / @supports）子树里是否包含未进层的规则 */
function hasUnlayeredRule(node) {
  if (node.type === 'rule') return true;
  if (node.type !== 'atrule' || !node.nodes) return false;
  if (node.name === 'layer' || isKeyframes(node) || node.name === 'font-face' || node.name === 'property') return false;
  return node.nodes.some(hasUnlayeredRule);
}

/** 把单个样式表里的顶层未进层节点按连续分组包进 @layer components{} */
function wrapVendorUnlayered(root, AtRule, targetLayer = 'components') {
  const nodes = [...root.nodes];
  let bucket = [];
  const flush = (beforeNode) => {
    if (!bucket.length) return;
    const layer = new AtRule({ name: 'layer', params: targetLayer, source: bucket[0].source });
    for (const item of bucket) layer.append(item);
    if (beforeNode) beforeNode.before(layer);
    else root.append(layer);
    bucket = [];
  };
  for (const node of nodes) {
    const needsWrap = node.type === 'rule' || (!keepTopLevel(node) && hasUnlayeredRule(node));
    if (needsWrap) {
      bucket.push(node);
    } else {
      flush(node);
    }
  }
  flush(null);
  return root;
}

/** @type {import('postcss').PluginCreator<void>} */
const wrapVendorLayer = () => ({
  postcssPlugin: 'covey-wrap-vendor-layer',
  OnceExit(root, { AtRule, result }) {
    const file = result.opts.from || root.source?.input.file;
    if (isVendorFile(file)) wrapVendorUnlayered(root, AtRule);
  },
});
wrapVendorLayer.postcss = true;

module.exports = wrapVendorLayer;
module.exports.isVendorFile = isVendorFile;
module.exports.wrapVendorUnlayered = wrapVendorUnlayered;
