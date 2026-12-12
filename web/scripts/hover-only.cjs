/**
 * 悬停样式只给有鼠标的设备（T1002）：构建时把写了 `:hover` 的规则包进 `@media (hover:hover)`。
 *
 * 触屏没有悬停：手指点一下，浏览器把被点的那行当成“悬停”，底色、描边一直留着，直到点别处（“粘住”），
 * 看着像网页。样式表里 158 行带 `:hover`，逐个改容易漏、新写的又会忘，所以在构建时统一包。
 *
 * - 一条规则里既有悬停又有别的选择器（`.a:hover, .a:focus-visible`）：悬停的拆出来包，别的原样留着。
 * - 靠悬停“露出来”的（声明里有 opacity、display、visibility、pointer-events）不包：触屏上点一下露出操作按钮
 *   （复制、引用、改）是现在唯一的入口，包了就点不到了。
 * - 已经写在 `@media (hover:hover)` 或 `(hover:none)` 里的不动。
 */
'use strict';

const REVEAL = /^(opacity|display|visibility|pointer-events)$/u;

function insideHoverMedia(node) {
  for (let p = node.parent; p; p = p.parent) {
    if (p.type === 'atrule' && p.name === 'media' && /hover\s*:/u.test(p.params)) return true;
  }
  return false;
}

function reveals(rule) {
  let found = false;
  rule.each((child) => {
    if (child.type === 'decl' && REVEAL.test(child.prop)) found = true;
  });
  return found;
}

/** @type {import('postcss').PluginCreator<void>} */
const hoverOnly = () => ({
  postcssPlugin: 'covey-hover-only',
  OnceExit(root, { AtRule }) {
    const todo = [];
    root.walkRules((rule) => {
      if (!rule.selector.includes(':hover')) return;
      if (rule.parent && rule.parent.type === 'atrule' && /keyframes$/u.test(rule.parent.name)) return;
      if (insideHoverMedia(rule) || reveals(rule)) return;
      todo.push(rule);
    });
    for (const rule of todo) {
      const hover = rule.selectors.filter((s) => s.includes(':hover'));
      const rest = rule.selectors.filter((s) => !s.includes(':hover'));
      const media = new AtRule({ name: 'media', params: '(hover:hover)' });
      if (rest.length) {
        const copy = rule.clone({ selectors: hover });
        rule.selectors = rest;
        media.append(copy);
        rule.after(media);
      } else {
        rule.replaceWith(media);
        media.append(rule);
      }
    }
  },
});
hoverOnly.postcss = true;

module.exports = hoverOnly;
