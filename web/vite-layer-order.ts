/**
 * 构建期与运行时样式分层守卫（docs/ui.md 样式分层与设计令牌），托管和自托管两份构建配置共用：
 *
 * 1. 运行时拦截（transform）：sonner 等库会在模块加载时用 __insertCSS 动态往 <head> 插入未进层 <style>，
 *    这里将其包裹进完整的 @layer 声明与 @layer components{}，避免运行时未进层规则压过 @layer ui/phone/state。
 * 2. 构建末校验（writeBundle）：按浏览器规则核查最终产物：
 *    - 每张样式表里的顶层 @layer 出现顺序必须是 layers.css 声明的前缀；
 *    - index.html 按出现先后读完内联 <style> 与 <link rel="stylesheet"> 后层序与 layers.css 一致；
 *    - 不允许存在 layers.css 未声明的额外顶层 @layer；
 *    - 不允许存在任何未进 @layer 的顶层样式规则（含全局 reset、第三方组件覆写、裸 :root/.cv.light 变量块等），
 *      确保托管与自托管最终 CSS 资产均做到 0 顶层未进层规则。
 */
import path from 'node:path';
import postcss, { type AtRule, type ChildNode, type Container, type Rule } from 'postcss';
import type { Plugin } from 'vite';
import layerOrderCss from './scripts/layer-order.cjs';

/** layers.css 声明的层，按先后 */
export const DECLARED: readonly string[] = layerOrderCss.NAMES;

/** <head> 里按出现先后的样式：内联 <style> 的内容，<link rel="stylesheet"> 的地址 */
export function headSheets(html: string): Array<{ css: string } | { href: string }> {
  const out: Array<{ css: string } | { href: string }> = [];
  const re = /<style\b[^>]*>([\s\S]*?)<\/style>|<link\b([^>]*)>/giu;
  for (const m of html.matchAll(re)) {
    if (m[1] !== undefined) {
      out.push({ css: m[1] });
      continue;
    }
    const attrs: string = m[2];
    if (!/\brel\s*=\s*["']?stylesheet\b/iu.test(attrs)) continue;
    const href: RegExpMatchArray | null = /\bhref\s*=\s*["']?([^"'\s>]+)/iu.exec(attrs);
    if (href) out.push({ href: href[1] });
  }
  return out;
}

const insideLayer = (node: ChildNode): boolean => {
  for (let p: Container | undefined = node.parent as Container | undefined; p && p.type !== 'root'; p = p.parent as Container | undefined) {
    if (p.type === 'atrule' && ((p as AtRule).name === 'layer' || /keyframes$/u.test((p as AtRule).name))) return true;
  }
  return false;
};

/** 一张样式表里第一次写到的顶层 @layer 名字，按出现先后（声明和带内容的都算；嵌在别的层里的子层不算） */
export function layersIn(css: string): string[] {
  const out: string[] = [];
  postcss.parse(css).walkAtRules('layer', (at: AtRule) => {
    if (insideLayer(at)) return;
    const names: string[] = at.nodes ? [at.params.trim() || '<匿名层>'] : at.params.split(',').map((s: string) => s.trim());
    for (const n of names) if (!out.includes(n)) out.push(n);
  });
  return out;
}

/** 没进层的全局 reset：选择器里没有类、id、属性（只有通配符、标签、:root、伪类伪元素），又改了外边距或内边距 */
export function unlayeredResets(css: string): string[] {
  const out: string[] = [];
  postcss.parse(css).walkRules((r: Rule) => {
    if (insideLayer(r)) return;
    if (r.selectors.some((s: string) => /[.#[]/u.test(s))) return;
    if (r.nodes.some((d: ChildNode) => d.type === 'decl' && /^(?:margin|padding)/u.test(d.prop))) out.push(r.selector);
  });
  return out;
}

/** 所有未进 @layer 的顶层样式规则（排除 @keyframes 内关键帧）：层外规则在级联中压过全部 @layer */
export function unlayeredRules(css: string): string[] {
  const out: string[] = [];
  postcss.parse(css).walkRules((r: Rule) => {
    if (insideLayer(r)) return;
    if (!r.nodes || r.nodes.length === 0) return;
    out.push(r.selector.replace(/\s+/gu, ' ').trim());
  });
  return out;
}

/** 将 sonner 等第三方库运行期 __insertCSS 动态注入的样式收进 @layer components{}，避免层外样式压过工作台分层 */
export function wrapSonnerRuntimeCss(code: string, id: string): string | null {
  if (!/(?:^|[\\/])node_modules[\\/]sonner[\\/]/u.test(id.split('?')[0])) return null;
  const target = 'function __insertCSS(code) {';
  const idx: number = code.indexOf(target);
  if (idx < 0) return null;
  const prelude = `@layer ${DECLARED.join(',')};`;
  const patch = `${target}if(code&&!/^\\s*@layer\\b/.test(code)){code=${JSON.stringify(prelude)}+"@layer components{"+code+"}";}`;
  return code.slice(0, idx) + patch + code.slice(idx + target.length);
}

/**
 * 构建出来的页面层序与入层完整性核查：
 * declared 是 layers.css 声明的层，html 是 index.html，css 是全部构建产出的样式表（文件名 → 内容）。
 * 返回问题清单，空数组即通过。
 */
export function layerProblems(declared: readonly string[], html: string, css: ReadonlyMap<string, string>): string[] {
  const byName = new Map<string, string>([...css].map(([file, text]) => [path.basename(file), text]));
  const order: string[] = [];
  const problems: string[] = [];
  for (const sheet of headSheets(html)) {
    if ('css' in sheet && layersIn(sheet.css).length > 0) {
      problems.push('index.html 内联 <style> 含有 @layer 声明：托管构建 clean-css 压缩时会连带丢弃后续规则（如 .boot-ph）');
    }
    const text: string | undefined = 'css' in sheet ? sheet.css : byName.get(path.basename(sheet.href.split('?')[0]));
    if (text === undefined) continue;
    for (const n of layersIn(text)) if (!order.includes(n)) order.push(n);
  }
  if (order.filter((n: string) => declared.includes(n)).join(',') !== declared.join(',')) {
    problems.push(`页面上层的先后是 ${order.join(' → ') || '（没有）'}，layers.css 写的是 ${declared.join(' → ')}`);
  }
  for (const [file, text] of css) {
    const layers: string[] = layersIn(text);
    if (layers.join(',') !== declared.slice(0, layers.length).join(',')) {
      problems.push(`${file} 里层的先后是 ${layers.join(' → ')}，不是 layers.css 声明的开头一段：它先挂上来时层的先后就乱了`);
    }
    const extra: string[] = layers.filter((n: string) => !declared.includes(n));
    if (extra.length) problems.push(`${file} 用了 layers.css 没写的层 ${extra.join('、')}：它们会排到 state 后面、压过所有层`);
    const resets: string[] = unlayeredResets(text);
    if (resets.length) problems.push(`${file} 有没进层的全局 reset（${resets.slice(0, 3).join('；')}${resets.length > 3 ? ` 等 ${resets.length} 条` : ''}）：会压过所有层`);
    const unlayered: string[] = unlayeredRules(text);
    if (unlayered.length) {
      problems.push(`${file} 有 ${unlayered.length} 条没进 @layer 的顶层规则（${unlayered.slice(0, 3).join('；')}${unlayered.length > 3 ? ` 等 ${unlayered.length} 条` : ''}）：会压过所有受控层`);
    }
  }
  return problems;
}

export function layerOrder(): Plugin {
  return {
    name: 'covey-layer-order',
    transform(code: string, id: string) {
      const next: string | null = wrapSonnerRuntimeCss(code, id);
      return next ? { code: next, map: null } : null;
    },
    writeBundle(_options, bundle) {
      // 托管构建的 index.html 在构建结果里叫 client/index.html（它的预设最后才挪到外层并压缩，压缩不改样式表的先后）
      const page = Object.values(bundle).find((out) => out.type === 'asset' && path.basename(out.fileName) === 'index.html');
      if (!page || page.type !== 'asset') this.error('样式层序检查（vite-layer-order.ts）：构建结果里没有 index.html');
      const css = new Map<string, string>();
      for (const out of Object.values(bundle)) {
        if (out.type === 'asset' && out.fileName.endsWith('.css')) css.set(out.fileName, String(out.source));
      }
      const problems: string[] = layerProblems(DECLARED, String(page.source), css);
      if (problems.length) this.error(`样式层序检查没过（vite-layer-order.ts）：\n- ${problems.join('\n- ')}`);
    },
  };
}
