/**
 * 排版插件（@tailwindcss/typography）生成的 .prose 一族挪进 @layer components（说明见 docs/ui.md 样式分层与设计令牌）。
 *
 * Tailwind v4 把 .prose 和别的工具类一起放在 utilities；layers.css 把 utilities 抬到旧样式表和新写的各层上面以后，
 * .prose 自带的字号、行高、段落外边距（.prose :where(p){margin-top:1.25em} 这种）会反过来压掉 Covey 自己给回答正文写的排版
 * （cv/ 里 .cv .mdans .prose、.cv .conv .mdans p 这些）。.prose 本来就是“一整块正文的默认样子”，Tailwind v3 也是把它放在
 * components 里：这里挪回去，正文排版仍是“插件给底子、Covey 的样式表在上面改”，真正的工具类（max-w-none 之类）照旧压过它。
 *
 * - 只挪选择器全是 .prose 一族（.prose、.prose-invert、带变体前缀的 dark:prose-invert）的规则，和里面只有这种规则的
 *   @supports、@media；混着别的类的不动。
 * - 放在 @tailwindcss/postcss 后面、layer-order.cjs 前面：层的先后由开头那句声明定，挪到哪个位置不影响先后。
 */
'use strict';

/** 选择器里的类名是不是 .prose 一族（带 Tailwind 变体前缀的也算，如 .dark\:prose-invert） */
const PROSE = /\.(?:[\w-]+\\:)*prose(?:-[\w-]+)?(?![\w\\-])/u;

/** 一条规则的每个选择器都落在 .prose 一族上 */
function isProseRule(rule) {
  return rule.selectors.length > 0 && rule.selectors.every((sel) => PROSE.test(sel));
}

/** utilities 层里直接的一项：.prose 一族的规则，或里面只有这种规则的 @supports、@media（插件给 kbd 阴影写的 color-mix 分支） */
function isProseNode(node) {
  if (node.type === 'rule') return isProseRule(node);
  if (node.type !== 'atrule' || !['supports', 'media'].includes(node.name) || !node.nodes?.length) return false;
  let rules = 0;
  let others = 0;
  node.walk((child) => {
    if (child.type === 'rule') {
      if (isProseRule(child)) rules += 1;
      else others += 1;
    }
  });
  return rules > 0 && others === 0;
}

/** @type {import('postcss').PluginCreator<void>} */
const proseLayer = () => ({
  postcssPlugin: 'covey-prose-layer',
  OnceExit(root, { AtRule }) {
    root.walkAtRules('layer', (at) => {
      if (!at.nodes || at.params.trim() !== 'utilities' || at.parent?.type !== 'root') return;
      const moved = at.nodes.filter(isProseNode);
      if (!moved.length) return;
      const components = new AtRule({ name: 'layer', params: 'components', source: at.source });
      at.before(components);
      for (const node of moved) components.append(node);
    });
  },
});
proseLayer.postcss = true;

module.exports = proseLayer;
module.exports.isProseRule = isProseRule;
module.exports.isProseNode = isProseNode;
