// 手机端静态规则（docs/testing.md 手机端静态规则）：网页样式表和页面代码里几类在手机上反复出问题的写法，按文件数出来，
// 和 tests/golden/phone-rules.json 的基线比：哪个文件多了就失败（新毛病当场拦下），少了也失败（改好了要把基线收紧，
// 免得以后悄悄退回去）。改好之后跑 `node web/scripts/phone-rules.test.mjs --write` 重写基线，和改动一起提交；
// `--list` 列出现在每一处，带文件和行号。
// 解析沿用 phone-overflow.test.mjs 的做法：PostCSS 读样式表，嵌套写法（.cv{ & .x{} }）展开成完整选择器，
// 祖先里的 @media 决定这条规则在不在手机上生效。旧样式表名单里的文件先按构建的样子整个包进 @layer legacy
// （scripts/wrap-legacy-layer.cjs），量的是浏览器拿到的样子。真浏览器里量的是 scripts/web_shots.py --stability 的手机矩阵。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { specificity } from './css-specificity.mjs';

const require = createRequire(import.meta.url);
const { LEGACY, wrapLegacy } = require('./wrap-legacy-layer.cjs');
const LEGACY_FILES = new Set(LEGACY);

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '..', 'client', 'src');
const CV = path.join(SRC, 'cv');
const GOLDEN = path.resolve(HERE, '..', '..', 'tests', 'golden', 'phone-rules.json');

/** 规则的键（基线里用它）和一句话说明 */
export const RULES = {
  breakpoint: '屏宽断点只用 767/768（手机）和 1023/1024（窄电脑），组件自己按容器宽度变用 @container',
  layer: '样式规则都写在 @layer 里：没进层的样式压过所有层，分层就破了',
  'safe-area': 'env(safe-area-inset-*) 只在 cv/tokens.css 里读一次，别处用它定义的变量',
  vh: '手机上生效的样式不用裸 vh（飞书和 Safari 的工具栏一伸一缩，vh 比看得见的高），用 dvh 或 --app-h',
  'fixed-width': '手机上生效的样式不写没有上限的 360px 以上固定宽（375 宽的手机直接出框），要配 max-width',
  'badge-lift': '不为右下角平台浮标抬高整页、底部固定区或常驻留空带（禁 --badge-lift、--badge-safe、usePlatformBadge）；--wm-inset 仅许用于无底栏手机列表的末尾 padding-bottom 与底部弹层 .m-sheet 的 padding-bottom',
  'global-svg': '不对所有 svg 写死宽高和描边（.cv svg{width;stroke}）：会把显式给了尺寸的图标和图表里的 svg 一起改掉',
  nowrap: 'white-space:nowrap 要配省略号（text-overflow:ellipsis），或者是 tags.css 短标签表里的类、HScroll 横滑框里的东西',
  actions: 'cv/actions.ts 里每个动作写明手机上从哪进（phone），或者写明只在电脑上有和理由（desktopOnly）',
  tokens: 'cv/tokens.css 里有的变量别处不在同一处再定义一份（含在 .cv* 根上重定义 :root 令牌）：旧样式表的层或根上覆写会把令牌盖了',
  'raw-hex': '新进层样式表（非 legacy、非 cv/tokens.css）不写裸十六进制色值（#xxx），颜色只在 cv/tokens.css 定义令牌并用 var(--…) 读',
  'column-align': '手机上竖过来的 flex 行要在竖过来的那条规则里自己定横向对齐：更早的 align-items:center、text-align:center（多半是它横排时的旧写法）会让整块内容居中、长行顶出屏幕；<button> 竖过来还要写 text-align，不然字跟着按钮默认居中',
};

const ALLOWED_WIDTHS = { max: new Set([767, 767.98, 1023, 1023.98]), min: new Set([768, 1024]) };
const TOKENS = 'cv/tokens.css';
const BARE_HEX = /(?<![\w-])#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/gu;
/** 令牌挂在哪：:root（和主题无关的尺寸）或 .cv 元素自己身上（.cv、.cv.light、.cv:not(.m):not(.light)，不带后代）；别的是 null */
const tokenHome = (sel) => (/^(:root|html)$/u.test(sel) ? 'root' : /^\.cv(?:\.[\w-]+|:not\([^()]*\)|\[[^\]]*\])*$/u.test(sel) ? 'cv' : null);
const BARE_VH = /(?<![\w-])(\d+(?:\.\d+)?)vh\b/gu;
const ROOTS = new Set(['.cv', '.cv.m', '.cv.narrow', '.cv.light', '.cv.dark', '.cv.m.notabs', 'html', 'body', ':root', '#root']);

function walkFiles(dir, exts) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkFiles(full, exts));
    else if (exts.some((ext) => entry.name.endsWith(ext)) && !entry.name.endsWith('.d.ts')) out.push(full);
  }
  return out;
}

/** cv/ 下的样式表和 client/src 下的页面代码：[相对 client/src 的路径, 内容] */
export function sources() {
  const read = (files) => files.sort().map((f) => [path.relative(SRC, f).split(path.sep).join('/'), fs.readFileSync(f, 'utf8')]);
  return { css: read(walkFiles(CV, ['.css'])), code: read(walkFiles(SRC, ['.ts', '.tsx'])) };
}

/** 嵌套写法展开成完整选择器 */
function fullSelectors(rule) {
  let sels = rule.selectors;
  for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
    if (p.type !== 'rule') continue;
    sels = p.selectors.flatMap((ps) => sels.map((s) => (s.includes('&') ? s.replaceAll('&', ps) : `${ps} ${s}`)));
  }
  return sels;
}

const ancestors = (node) => { const out = []; for (let p = node.parent; p && p.type !== 'root'; p = p.parent) out.push(p); return out; };
const inKeyframes = (node) => ancestors(node).some((p) => p.type === 'atrule' && /keyframes$/u.test(p.name));

/** 这条规则在手机上生效吗：祖先 @media 只在宽屏（min-width ≥ 768）、能悬停的指针下生效，或选择器写明 :not(.m)，就不算 */
export function onPhone(rule, sel) {
  for (const p of ancestors(rule)) {
    if (p.type !== 'atrule' || p.name !== 'media') continue;
    const min = /min-width\s*:\s*([\d.]+)px/u.exec(p.params) || /width\s*>=?\s*([\d.]+)px/u.exec(p.params);
    if (min && Number(min[1]) >= 768) return false;
    if (/\(hover\s*:\s*hover\)|\(pointer\s*:\s*fine\)/u.test(p.params)) return false;
  }
  return !/:not\(\.m\)|\.cv\.narrow\b/u.test(sel);
}

const finding = (rule, file, node, what) => ({ rule, file, line: node?.source?.start?.line ?? 0, what: what.replace(/\s+/gu, ' ') });
const declsOf = (rule) => { const d = {}; rule.each((n) => { if (n.type === 'decl') d[n.prop.toLowerCase()] = n.value.trim(); }); return d; };

/** tags.css 短标签表里的类（.cv :where(.short, .tag, …){white-space:nowrap}） */
export function shortTags(css) {
  const names = new Set();
  postcss.parse(css).walkRules((rule) => {
    if (!/white-space\s*:\s*nowrap/u.test(rule.toString())) return;
    for (const m of rule.selector.matchAll(/\.([\w-]+)/gu)) names.add(m[1]);
  });
  names.delete('cv');
  return names;
}

/** 选择器最后一段里的第一个类：认它是给哪种盒子写的 */
const target = (sel) => {
  const last = sel.trim().split(/\s*[>+~]\s*|\s+/u).pop() || '';
  return (/\.([\w-]+)/u.exec(last.replace(/:(is|not|has|where)\([^()]*\)/gu, '')) || [])[1] || '';
};

/** 选择器是不是只落在“所有 svg”上：最后一段是不带类和属性的 svg，前面只有 .cv、html 这类根。
 *  svg:where(.lucide)、svg:is([width]) 这种在括号里收窄到某一类的不算（权重和 svg 一样，只管那一类） */
export function globalSvg(sel) {
  const parts = sel.trim().replace(/\s*([>+~])\s*/gu, ' ').split(/\s+/u);
  const last = parts.pop() || '';
  if (!/^svg(:[\w-]+(\([^()]*\))?)*$/u.test(last)) return false;
  if (/:(where|is)\([^()]*[.[]/u.test(last)) return false;
  return parts.every((p) => ROOTS.has(p));
}

/** 媒体查询里不在允许表里的屏宽 */
export function badWidths(params) {
  const bad = [];
  for (const m of params.matchAll(/(max|min)-width\s*:\s*([\d.]+)px/gu)) if (!ALLOWED_WIDTHS[m[1]].has(Number(m[2]))) bad.push(`${m[1]}-width:${m[2]}px`);
  for (const m of params.matchAll(/width\s*(<=?|>=?)\s*([\d.]+)px/gu)) {
    const n = Number(m[2]);
    const ok = { '<': [768, 1024], '<=': [767, 767.98, 1023, 1023.98], '>': [767, 767.98, 1023, 1023.98], '>=': [768, 1024] }[m[1]];
    if (!ok.includes(n)) bad.push(`width${m[1]}${m[2]}px`);
  }
  return bad;
}

const WM_LIST_FILES = new Set(['cv/m/shell.css', 'cv/m/project-brief.css']);
const WM_LIST_TARGETS = new Set(['.tl-page', '.pl-page', '.pm-scroll', '.scroll', '.st-wrap', '.bo-grid']);

/** 展开单层 :is(...) 便于核对 --wm-inset 仅落在批准的选择器上 */
function expandSimpleIs(sel) {
  const clean = sel.replace(/\s+/gu, ' ').trim();
  const m = /:is\(([^()]+)\)/u.exec(clean);
  if (!m) return [clean];
  const pre = clean.slice(0, m.index);
  const suf = clean.slice(m.index + m[0].length);
  return m[1].split(',').flatMap((part) => expandSimpleIs(`${pre}${part.trim()}${suf}`));
}

/** --wm-inset / --wm-clear-y 仅允许用于底部弹层 .m-sheet 与无底栏手机列表的末尾 padding-bottom */
function allowedWmInsetDecl(file, decl) {
  if (decl.prop.toLowerCase() !== 'padding-bottom') return false;
  if (!decl.parent || decl.parent.type !== 'rule') return false;
  const sels = fullSelectors(decl.parent).flatMap(expandSimpleIs);
  if (sels.length === 0) return false;
  if (file === 'cv/m/primitives.css') {
    return sels.every((s) => /\.has-plat-badge\b/u.test(s) && /\.m-sheet$/u.test(s));
  }
  if (WM_LIST_FILES.has(file)) {
    return sels.every((s) => {
      if (!/\.cv\.m\.notabs\.has-plat-badge\b/u.test(s)) return false;
      const tail = s.trim().split(/\s+/u).pop() || '';
      return WM_LIST_TARGETS.has(tail);
    });
  }
  return false;
}

/** 样式表里的违规：每处一条 {rule, file, line, what} */
export function cssFindings(files) {
  const out = [];
  const tagsFile = files.find(([name]) => name === 'cv/tags.css');
  const shorts = tagsFile ? shortTags(tagsFile[1]) : new Set();
  const parsed = files.map(([name, css]) => {
    const root = postcss.parse(css, { from: name });
    return [name, LEGACY_FILES.has(name) ? wrapLegacy(root, postcss.AtRule, name) : root];
  });
  // tokens.css 定义的变量和它挂在哪（变量 → 'root:--sp-2'、'cv:--s1'）：别处在同一处再定义就算
  const tokens = new Set();
  for (const [name, root] of parsed) {
    if (name !== TOKENS) continue;
    root.walkDecls(/^--/u, (decl) => { for (const s of fullSelectors(decl.parent)) tokens.add(`${tokenHome(s.trim())}:${decl.prop}`); });
  }
  // 哪些盒子在别处配了省略号（同一个类的 nowrap 和 ellipsis 常分两条写）
  const ellipsis = new Set();
  for (const [, root] of parsed) {
    root.walkRules((rule) => {
      if (!/ellipsis/u.test(declsOf(rule)['text-overflow'] || '')) return;
      for (const sel of fullSelectors(rule)) ellipsis.add(target(sel));
    });
  }
  for (const [name, root] of parsed) {
    root.walkAtRules('media', (at) => {
      for (const w of badWidths(at.params)) out.push(finding('breakpoint', name, at, `@media ${at.params.trim()}（${w}）`));
    });
    root.walkDecls((decl) => {
      if (name !== TOKENS && /env\(\s*safe-area-inset-/u.test(decl.value)) out.push(finding('safe-area', name, decl, `${decl.prop}: ${decl.value}`));
      if (/--badge-(lift|safe)\b/u.test(decl.prop + decl.value)) out.push(finding('badge-lift', name, decl, `${decl.prop}: ${decl.value}`));
      if (name !== TOKENS && /--wm-(inset|clear-y)\b/u.test(decl.prop + decl.value) && !allowedWmInsetDecl(name, decl)) {
        out.push(finding('badge-lift', name, decl, `${decl.prop}: ${decl.value}`));
      }
      if (name !== TOKENS && !LEGACY_FILES.has(name)) {
        const val = decl.value.replace(/url\([^)]*\)/gu, '');
        for (const m of val.matchAll(BARE_HEX)) out.push(finding('raw-hex', name, decl, `${decl.prop}: ${decl.value}（${m[0]}）`));
      }
    });
    root.walkRules((rule) => {
      if (inKeyframes(rule)) return;
      const sels = fullSelectors(rule);
      const sel = sels.join(', ');
      const decls = declsOf(rule);
      const hasDecls = Object.keys(decls).length > 0;
      if (hasDecls && !ancestors(rule).some((p) => p.type === 'atrule' && p.name === 'layer')) out.push(finding('layer', name, rule, sel));
      if (name !== TOKENS) {
        const homes = new Set(sels.map((s) => tokenHome(s.trim())).filter(Boolean));
        rule.each((n) => {
          const hit = n.type === 'decl' && [...homes].some((h) => tokens.has(`${h}:${n.prop}`) || (h === 'cv' && tokens.has(`root:${n.prop}`)));
          if (hit) out.push(finding('tokens', name, n, `${sel} { ${n.prop}: ${n.value} }`));
        });
      }
      const phone = sels.some((s) => onPhone(rule, s));
      if (phone) {
        rule.each((n) => {
          if (n.type !== 'decl') return;
          for (const m of n.value.matchAll(BARE_VH)) out.push(finding('vh', name, n, `${sel} { ${n.prop}: ${n.value} }（${m[0]}）`));
          if (!['width', 'min-width'].includes(n.prop)) return;
          const px = /^([\d.]+)px$/u.exec(n.value);
          const capped = decls['max-width'] && decls['max-width'] !== 'none';
          if (px && Number(px[1]) >= 360 && !capped) out.push(finding('fixed-width', name, n, `${sel} { ${n.prop}: ${n.value} }`));
        });
      }
      if (['width', 'height', 'stroke', 'stroke-width'].some((p) => p in decls) && sels.some(globalSvg)) {
        out.push(finding('global-svg', name, rule, `${sel} { ${['width', 'height', 'stroke', 'stroke-width'].filter((p) => p in decls).join(', ')} }`));
      }
      if (/^nowrap\b/u.test(decls['white-space'] || '') && name !== 'cv/tags.css') {
        const fine = /ellipsis/u.test(decls['text-overflow'] || '') || /\[data-hscroll\]/u.test(sel)
          || sels.every((s) => shorts.has(target(s)) || ellipsis.has(target(s)));
        if (!fine) out.push(finding('nowrap', name, rule, sel));
      }
    });
  }
  return out;
}

const lineOf = (text, index) => text.slice(0, index).split('\n').length;

/** 页面代码里的违规：行内样式的 vh、safe-area、写死的宽，平台浮标抬高，JS 里的屏宽断点 */
export function codeFindings(files) {
  const out = [];
  for (const [name, text] of files) {
    const at = (rule, index, what) => out.push({ rule, file: name, line: lineOf(text, index), what });
    for (const m of text.matchAll(/--badge-(lift|safe)\b|\busePlatformBadge\b/gu)) at('badge-lift', m.index, m[0]);
    if (name !== 'cv/Shell.tsx' && name !== 'cv/look.gen.ts') {
      for (const m of text.matchAll(/--wm-(inset|clear-y)\b/gu)) at('badge-lift', m.index, m[0]);
    }
    for (const m of text.matchAll(/(['"`])[^'"`\n]*?\b\d+(?:\.\d+)?vh\b[^'"`\n]*?\1/gu)) at('vh', m.index, m[0]);
    for (const m of text.matchAll(/env\(\s*safe-area-inset-[\w-]+/gu)) at('safe-area', m.index, m[0]);
    for (const m of text.matchAll(/(?<![\w-])(width|minWidth)\s*:\s*(\d{3,4})(?![\d.]|\s*[*/+-])/gu)) {
      if (Number(m[2]) >= 360) at('fixed-width', m.index, m[0]);
    }
    for (const m of text.matchAll(/matchMedia\(\s*(['"`])([^'"`]*)\1/gu)) for (const w of badWidths(m[2])) at('breakpoint', m.index, `matchMedia('${m[2]}')（${w}）`);
  }
  return out;
}

const LAYER_RANK = Object.fromEntries(require('./layer-order.cjs').NAMES.map((name, i) => [name, i]));
/** 规则所在的层排第几（没进层的压过所有层） */
const layerRank = (rule) => {
  const at = ancestors(rule).find((p) => p.type === 'atrule' && p.name === 'layer');
  return at ? (LAYER_RANK[at.params.trim()] ?? -1) : Infinity;
};
/** 选择器最后一段（伪元素、:hover 这类状态的不算默认样子，返回 null） */
const lastCompound = (sel) => {
  const last = sel.trim().split(/\s*[>+~]\s*|\s+/u).pop() || '';
  return /::?(before|after|placeholder|marker)|:(hover|active|focus|focus-visible|focus-within|disabled|checked)\b/u.test(last) ? null : last;
};
const OUTER_ROOTS = new Set(['cv', 'm', 'light', 'dark', 'narrow', 'notabs']);
const ALIGN_PROPS = ['display', 'flex-direction', 'flex-flow', 'align-items', 'place-items', 'text-align'];
const CENTER = /^(?:safe\s+|unsafe\s+)?center\b/u;

/** 页面代码里写死的 className：{file, line, tag, classes}。模板字符串只取写死的那几段，拼出来的类（tone-${x}、条件加的 on）不算 */
export function classLists(files) {
  const out = [];
  for (const [name, text] of files) {
    for (const m of text.matchAll(/className=(?:"([^"]*)"|\{`([^`]*)`\})/gu)) {
      const raw = m[1] ?? m[2].replace(/\$\{(?:[^{}]|\{[^{}]*\})*\}/gu, ' \u0000 ');
      const classes = raw.split(/\s+/u).filter((c) => c && !c.includes('\u0000') && /^[\w-]+$/u.test(c) && !c.endsWith('-'));
      if (classes.length === 0) continue;
      const open = text.lastIndexOf('<', m.index);
      const tag = (/^<([A-Za-z][\w.]*)/u.exec(text.slice(open, m.index)) || [])[1] || '';
      out.push({ file: name, line: lineOf(text, m.index), tag, classes: new Set(classes) });
    }
  }
  return out;
}

/** 手机上竖排的 flex 行没写自己的横向对齐（column-align）。一个元素在手机上胜出的 display、flex-direction 让它成了竖排的 flex，
 *  把它竖过来的那条规则（两者里胜出更晚的那条）却没定横向怎么对齐：
 *  - 胜出的 align-items:center 或 text-align:center 来自比它更早、更低的规则：多半是旧样式表里横排时的写法（同一个类的也算），
 *    竖过来以后整块内容居中，按最小内容宽度排的长行顶出右边；真要居中，就在竖过来的那条里再写一遍；
 *  - <button> 竖过来，没有哪条规则写 text-align（按钮默认字居中），又没写 align-items:center 表明就要居中。
 *  胜出按 @layer 先后、优先级、出现先后比；只看最后一段的类都在这个元素上、手机上生效、不带 :hover 这类状态的规则。 */
export function columnAlignFindings(cssFiles, codeFiles) {
  const entries = [];
  let order = 0;
  for (const [name, css] of cssFiles) {
    const root = postcss.parse(css, { from: name });
    (LEGACY_FILES.has(name) ? wrapLegacy(root, postcss.AtRule, name) : root).walkRules((rule) => {
      order += 1;
      if (inKeyframes(rule)) return;
      const d = declsOf(rule);
      if (!ALIGN_PROPS.some((p) => p in d)) return;
      const decls = { display: d.display, dir: d['flex-direction'] || (/\b(?:row|column)(?:-reverse)?\b/u.exec(d['flex-flow'] || '') || [])[0],
        align: d['align-items'] || d['place-items'], text: d['text-align'] };
      for (const sel of fullSelectors(rule)) {
        const last = lastCompound(sel);
        if (!last || !onPhone(rule, sel)) continue;
        const classes = [...last.replace(/:(is|not|has|where)\([^()]*\)/gu, '').matchAll(/\.([\w-]+)/gu)].map((x) => x[1]).filter((c) => c !== 'cv' && c !== 'm');
        if (classes.length === 0) continue;
        // 前面几段里 .cv、.m、.light 这类根以外的类：要在同一个页面文件里出现过才算这条规则落得到（.bc .cur 不套到别处的 .cur 上）
        const outer = [...sel.trim().slice(0, sel.trim().length - last.length).matchAll(/\.([\w-]+)/gu)].map((x) => x[1]).filter((c) => !OUTER_ROOTS.has(c));
        entries.push({ sel: `${name}: ${sel.trim()}`, classes, outer, rank: [layerRank(rule), ...specificity(sel), order], ...decls });
      }
    });
  }
  const later = (a, b) => { for (let i = 0; i < a.rank.length; i += 1) if (a.rank[i] !== b.rank[i]) return a.rank[i] > b.rank[i]; return false; };
  const win = (list, key) => list.filter((e) => e[key]).reduce((best, e) => (!best || later(e, best) ? e : best), null);
  const lists = classLists(codeFiles);
  const inFile = new Map();
  for (const el of lists) inFile.set(el.file, new Set([...(inFile.get(el.file) || []), ...el.classes]));
  const out = [];
  for (const el of lists) {
    const seen = inFile.get(el.file);
    const here = entries.filter((e) => e.classes.every((c) => el.classes.has(c)) && e.outer.every((c) => seen.has(c)));
    const display = win(here, 'display');
    const dir = win(here, 'dir');
    if (!display || !/flex/u.test(display.display) || !dir || !/^column/u.test(dir.dir)) continue;
    const turned = later(dir, display) ? dir : display;
    const align = win(here, 'align');
    const text = win(here, 'text');
    const at = (what) => out.push({ rule: 'column-align', file: el.file, line: el.line,
      what: `<${el.tag || '?'} class="${[...el.classes].join(' ')}">：竖排 ${turned.sel}，${what}` });
    if (align && CENTER.test(align.align) && later(turned, align)) at(`align-items:center 来自更早的 ${align.sel}`);
    else if (text && CENTER.test(text.text) && later(turned, text)) at(`text-align:center 来自更早的 ${text.sel}`);
    else if (el.tag === 'button' && !text && !(align && CENTER.test(align.align))) at('按钮没写 text-align，字默认居中');
  }
  return out;
}

/** cv/actions.ts（共用操作清单）里没写手机入口、也没写只在电脑上有的动作。文件还没有时是空的 */
export function actionFindings(text, name = 'cv/actions.ts') {
  if (!text) return [];
  const out = [];
  for (const m of text.matchAll(/\{[^{}]*?\bid\s*:\s*(['"`])([\w.-]+)\1[^{}]*\}/gsu)) {
    const body = m[0];
    const phone = /\bphone\s*:\s*(['"`])\S[^'"`]*\1/u.test(body);
    const desktop = /\bdesktopOnly\s*:\s*(['"`])\S[^'"`]*\1/u.test(body);
    if (!phone && !desktop) out.push({ rule: 'actions', file: name, line: lineOf(text, m.index), what: `动作 ${m[2]} 没写 phone 或 desktopOnly` });
  }
  return out;
}

export function allFindings() {
  const { css, code } = sources();
  const actions = code.find(([name]) => name === 'cv/actions.ts');
  return [...cssFindings(css), ...codeFindings(code), ...columnAlignFindings(css, code), ...actionFindings(actions ? actions[1] : '')];
}

/** {规则: {文件: 处数}}，键都排好序，写进基线 */
export function counts(findings) {
  const out = Object.fromEntries(Object.keys(RULES).map((r) => [r, {}]));
  for (const f of findings) out[f.rule][f.file] = (out[f.rule][f.file] || 0) + 1;
  for (const r of Object.keys(out)) out[r] = Object.fromEntries(Object.entries(out[r]).sort(([a], [b]) => a.localeCompare(b)));
  return out;
}

/** 和基线比：多了的（新毛病）、少了的（改好了没收紧基线） */
export function ratchet(now, base) {
  const more = [];
  const fewer = [];
  for (const rule of Object.keys(RULES)) {
    const files = new Set([...Object.keys(now[rule] || {}), ...Object.keys(base[rule] || {})]);
    for (const file of files) {
      const a = (now[rule] || {})[file] || 0;
      const b = (base[rule] || {})[file] || 0;
      if (a > b) more.push({ rule, file, now: a, base: b });
      if (a < b) fewer.push({ rule, file, now: a, base: b });
    }
  }
  return { more, fewer };
}

const WHY = '手机端静态规则的棘轮基线：每条规则在每个文件里现有几处，只减不增。改好了跑 node web/scripts/phone-rules.test.mjs --write 收紧（docs/testing.md 手机端静态规则）';

if (process.argv.includes('--write')) {
  const rules = counts(allFindings());
  fs.writeFileSync(GOLDEN, JSON.stringify({ why: WHY, rules }, null, 1) + '\n');
  const total = Object.entries(rules).map(([r, files]) => `${r} ${Object.values(files).reduce((a, b) => a + b, 0)}`).join('，');
  console.log(`已写 ${path.relative(process.cwd(), GOLDEN)}：${total}`);
  process.exit(0);
}
if (process.argv.includes('--list')) {
  for (const f of allFindings()) console.log(`${f.rule}\t${f.file}:${f.line}\t${f.what}`);
  process.exit(0);
}

test('断点：767/768、1023/1024 放行，别的宽度和范围写法都算', () => {
  assert.deepEqual(badWidths('(max-width:767px)'), []);
  assert.deepEqual(badWidths('(min-width: 768px) and (max-width: 1023px)'), []);
  assert.deepEqual(badWidths('(width < 1024px)'), []);
  assert.deepEqual(badWidths('(max-width:640px)'), ['max-width:640px']);
  assert.deepEqual(badWidths('(width <= 760px)'), ['width<=760px']);
  const found = cssFindings([['cv/x.css', '@layer legacy{@media (max-width:520px){.cv .a{color:red}}}']]);
  assert.deepEqual(found.map((f) => f.rule), ['breakpoint']);
  const js = codeFindings([['cv/x.ts', "const m = window.matchMedia('(max-width: 760px)');"]]);
  assert.deepEqual(js.map((f) => [f.rule, f.line]), [['breakpoint', 1]]);
});

test('@layer：层外的每条样式规则都算，层里的、@keyframes 里的不算', () => {
  const css = '@layer base{.cv .a{color:red}}\n.cv .b{color:red}\n@keyframes k{from{opacity:0}to{opacity:1}}\n@media (max-width:767px){.cv .c{color:red}}';
  assert.deepEqual(cssFindings([['cv/x.css', css]]).filter((f) => f.rule === 'layer').map((f) => f.line), [2, 4]);
});

test('旧样式表名单里的文件按构建的样子先包进 legacy：它们层外的规则不算，名单外的新文件照算；名单里的自己写 @layer 报错', () => {
  const css = '.cv .a{color:red}\n@media (max-width:767px){.cv .b{color:red}}';
  assert.equal(cssFindings([['cv/table.css', css]]).filter((f) => f.rule === 'layer').length, 0);
  assert.deepEqual(cssFindings([['cv/m/x.css', css]]).filter((f) => f.rule === 'layer').map((f) => f.line), [1, 2]);
  assert.throws(() => cssFindings([['cv/table.css', '@layer phone{.cv .a{color:red}}']]), /不能自己写 @layer/u);
});

test('令牌只在 tokens.css 定义：别处同处重定义以及在 .cv* 根上重定义 :root 令牌都算，后代局部改与 :root 兜底色不算', () => {
  const tokens = '@layer theme{:root{--sp-2:8px;--hit:44px}.cv{--s1:#14161a;--t1:#f3f4f6}.cv.light{--s1:#fff}}';
  const css = ['.cv{--s1:#000}', '.cv.light{--t1:#111}', '.cv:not(.m):not(.light){--s1:#222}', '.cv .main{--s1:#333;--sp-2:4px}',
    '.cv{--sx-track:#262b36}', '.cv{& .x{color:red}; &.light{--s1:#eee}}', ':root{--sp-2:6px;--s1:#000}', '.cv{--sp-2:6px}', '.cv.m{--hit:36px}'].join('\n');
  const found = cssFindings([['cv/tokens.css', tokens], ['cv/v3.css', css]]).filter((f) => f.rule === 'tokens');
  assert.deepEqual(
    found.map((f) => [f.line, f.what.replace(/^.*\{ /u, '')]),
    [[1, '--s1: #000 }'], [2, '--t1: #111 }'], [3, '--s1: #222 }'], [6, '--s1: #eee }'], [7, '--sp-2: 6px }'], [8, '--sp-2: 6px }'], [9, '--hit: 36px }']],
    ':root 上的 --s1（look.gen.css 供 .cv 外弹层兜底）与后代上的局部覆写不算；.cv* 根上覆写 :root 令牌算违规',
  );
  assert.equal(cssFindings([['cv/tokens.css', tokens]]).filter((f) => f.rule === 'tokens').length, 0);
});

test('新进层样式表禁写裸十六进制色值：tokens.css 与 legacy 名单放行，非 legacy 新样式表一律拦截', () => {
  const tokens = '@layer theme{.cv{--s1:#14161a;--t1:#f3f4f6}}';
  const layered = '@layer ui{.cv .a{background:#f2f4f7;border:1px solid #e3e7ee;color:var(--t1);background-image:url(#grad)}}';
  const legacy = '.cv .old{background:#123456}';
  const found = cssFindings([['cv/tokens.css', tokens], ['cv/m/demo.css', layered], ['cv/table.css', legacy]]).filter((f) => f.rule === 'raw-hex');
  assert.deepEqual(found.map((f) => [f.file, f.what]), [
    ['cv/m/demo.css', 'background: #f2f4f7（#f2f4f7）'],
    ['cv/m/demo.css', 'border: 1px solid #e3e7ee（#e3e7ee）'],
  ]);
});

test('safe-area 只在 tokens.css 里读：别的样式表和行内样式里读都算', () => {
  const css = '@layer phone{.cv .a{padding-bottom:calc(8px + env(safe-area-inset-bottom))}}';
  assert.equal(cssFindings([['cv/tokens.css', css]]).filter((f) => f.rule === 'safe-area').length, 0);
  assert.equal(cssFindings([['cv/m/x.css', css]]).filter((f) => f.rule === 'safe-area').length, 1);
  assert.equal(cssFindings([['cv/feel.css', '.cv .a{padding-bottom:env(safe-area-inset-bottom)}']]).filter((f) => f.rule === 'safe-area').length, 1);
  assert.equal(codeFindings([['cv/A.tsx', "style={{ paddingBottom: 'env(safe-area-inset-bottom)' }}"]]).filter((f) => f.rule === 'safe-area').length, 1);
});

test('裸 vh：手机上生效的才算，dvh、只在宽屏生效的、:not(.m) 的不算；行内样式字符串里的也算', () => {
  const css = ['@layer x{.cv .a{max-height:78vh}', '.cv .b{max-height:78dvh}', '.cv:not(.m) .c{height:100vh}',
    '@media (min-width:1024px){.cv .d{height:100vh}}', '.cv .e{max-height:min(70vh,620px)}}'].join('\n');
  assert.deepEqual(cssFindings([['cv/x.css', css]]).filter((f) => f.rule === 'vh').map((f) => f.line), [1, 5]);
  assert.equal(codeFindings([['cv/Q.tsx', "style={desktop ? undefined : { maxHeight: '55vh' }}"]]).filter((f) => f.rule === 'vh').length, 1);
});

test('固定宽：手机上 ≥360px 又没有 max-width 才算', () => {
  const css = ['@layer x{.cv .a{width:376px}', '.cv .b{width:376px;max-width:calc(100vw - 16px)}', '.cv .c{width:340px}',
    '.cv:not(.m) .d{width:420px}', '.cv .e{min-width:400px}}'].join('\n');
  assert.deepEqual(cssFindings([['cv/x.css', css]]).filter((f) => f.rule === 'fixed-width').map((f) => f.line), [1, 5]);
  assert.deepEqual(codeFindings([['cv/S.tsx', 'const pop = { width: 376, zIndex: 70 }; const w = { width: 340 };']]).filter((f) => f.rule === 'fixed-width').map((f) => f.what), ['width: 376']);
});

test('平台浮标抬高：禁 --badge-lift/--badge-safe/usePlatformBadge，--wm-inset 仅允许用于底部弹层与无底栏列表末尾 padding-bottom', () => {
  const css = '.cv.m.notabs .mcomp{margin-bottom:calc(8px + var(--badge-lift, 0px))}';
  assert.equal(cssFindings([['cv/feel.css', css]]).filter((f) => f.rule === 'badge-lift').length, 1);
  const okSheet = '@layer ui{.cv.has-plat-badge .m-sheet{padding-bottom:calc(max(var(--sa-b),var(--wm-inset,var(--wm-clear-y))) + var(--sp-2))}}';
  const okList = '@layer phone{.cv.m.notabs.has-plat-badge :is(.tl-page,.st-wrap){padding-bottom:calc(var(--sp-8) + max(var(--sa-b),var(--wm-inset,var(--wm-clear-y))))}}';
  const badMargin = '@layer phone{.cv.m.notabs.has-plat-badge .tl-page{margin-bottom:var(--wm-inset)}}';
  const badDock = '@layer phone{.cv.m.has-plat-badge .mdock{padding-bottom:var(--wm-inset)}}';
  assert.equal(cssFindings([['cv/m/primitives.css', okSheet]]).filter((f) => f.rule === 'badge-lift').length, 0);
  assert.equal(cssFindings([['cv/m/shell.css', okList]]).filter((f) => f.rule === 'badge-lift').length, 0);
  assert.equal(cssFindings([['cv/m/shell.css', badMargin]]).filter((f) => f.rule === 'badge-lift').length, 1);
  assert.equal(cssFindings([['cv/m/conversation.css', badDock]]).filter((f) => f.rule === 'badge-lift').length, 1);
  const code = "const badge = usePlatformBadge();\nconst s = { '--badge-safe': '40px' };";
  assert.deepEqual(codeFindings([['cv/Shell.tsx', code]]).filter((f) => f.rule === 'badge-lift').map((f) => f.line), [1, 2]);
  assert.equal(codeFindings([['cv/Shell.tsx', "const s = { '--wm-inset': '45px' };"]]).filter((f) => f.rule === 'badge-lift').length, 0);
  assert.equal(codeFindings([['cv/Composer.tsx', "const s = { '--wm-inset': '45px' };"]]).filter((f) => f.rule === 'badge-lift').length, 1);
});

test('全局 svg：.cv 下所有 svg 写死宽高或描边才算，按钮里的、带类的不算', () => {
  assert.ok(globalSvg('.cv svg'));
  assert.ok(globalSvg('svg'));
  assert.ok(!globalSvg('.cv .btn svg'));
  assert.ok(!globalSvg('.cv svg.lucide'));
  assert.ok(!globalSvg('.cv :where(svg.lucide:not([width]))'));
  assert.ok(!globalSvg('.cv svg:where(.lucide)'));
  assert.ok(!globalSvg('.cv svg:where(.lucide[width="24"])'));
  assert.ok(globalSvg('.cv svg:not(:hover)'));
  const css = '.cv{svg{width:16px;stroke:currentColor}}\n.cv .btn svg{width:14px}\n.cv svg{color:red}';
  assert.deepEqual(cssFindings([['cv/covey.css', css]]).filter((f) => f.rule === 'global-svg').map((f) => f.line), [1]);
});

test('nowrap：同一条或同一个类别处配了省略号、在短标签表里、在横滑框里的不算', () => {
  const tags = '.cv :where(.short, .tag, .kbd){white-space:nowrap;flex-shrink:0}';
  const css = ['@layer x{.cv .a{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}', '.cv .b{white-space:nowrap}',
    '.cv .c{white-space:nowrap}', '.cv .c{overflow:hidden;text-overflow:ellipsis}', '.cv .row .tag{white-space:nowrap}',
    '.cv [data-hscroll] .x{white-space:nowrap}}'].join('\n');
  const found = cssFindings([['cv/tags.css', tags], ['cv/x.css', css]]).filter((f) => f.rule === 'nowrap');
  assert.deepEqual(found.map((f) => [f.file, f.line]), [['cv/x.css', 2]]);
});

test('竖排对齐：把行竖过来的那条规则没定横向对齐，更早的 align-items/text-align:center 就算；同一条里、更晚写明的不算', () => {
  // 看板「在做」那次：电脑那行（旧样式表、横排网格）的 align-items:center，手机层把同一个元素改成竖排 flex 却没改对齐
  const legacy = ['.nb-trow{display:grid;align-items:center}', '.nb-row{display:flex;align-items:center}', '.card{text-align:center}'].join('\n');
  const phone = ['@layer phone{.cv.m .nb-mrun{display:flex;flex-direction:column}',
    '.cv.m .nb-row{flex-direction:column}',
    '.cv.m .ok1{display:flex;flex-direction:column;align-items:center}',
    '.cv.m .ok2{display:flex;flex-direction:column;align-items:stretch;text-align:left}',
    '.cv.m .card{display:flex;flex-direction:column}',
    '.cv.m .mb{display:flex;flex-direction:column}',
    '.cv.m .mb2{display:flex;flex-direction:column;text-align:left}}'].join('\n');
  const code = [
    '<div className="nb-trow nb-mrun">', '<a className="nb-row">', '<div className="nb-trow ok1">', '<div className="nb-trow ok2">',
    '<div className={`card ${on ? "on" : ""}`}>', '<button className="mb">', '<button className="mb2">', '<div className="nb-mrun"><b className="x">',
  ].join('\n');
  const found = columnAlignFindings([['cv/table.css', legacy], ['cv/m/x.css', phone]], [['cv/X.tsx', code]]);
  assert.deepEqual(found.map((f) => [f.line, f.what.replace(/^.*?：竖排 [^，]*，/u, '')]), [
    [1, 'align-items:center 来自更早的 cv/table.css: .nb-trow'],
    [2, 'align-items:center 来自更早的 cv/table.css: .nb-row'],
    [5, 'text-align:center 来自更早的 cv/table.css: .card'],
    [6, '按钮没写 text-align，字默认居中'],
  ], '同一个类的旧横排写法也算；竖过来的那条自己写了 align-items 或 text-align 的不算；只挂了 nb-mrun 的那一行没有旧类，不算');
  // 只在宽屏生效、写明 :not(.m) 的竖排不管
  const wide = '@layer desktop{@media (min-width:1024px){.cv .w{display:flex;flex-direction:column}}.cv:not(.m) .v{display:flex;flex-direction:column}}';
  assert.deepEqual(columnAlignFindings([['cv/table.css', '.w,.v{align-items:center}'], ['cv/m/y.css', wide]], [['cv/Y.tsx', '<div className="w v">']]), []);
});

test('actions.ts：每个动作写 phone 或 desktopOnly；文件还没有时不算', () => {
  assert.deepEqual(actionFindings(''), []);
  const text = "export const ACTIONS = [\n  { id: 'pin', phone: '页头 ⋯' },\n  { id: 'rename' },\n  { id: 'drag', desktopOnly: '拖拽排序要鼠标' },\n];";
  assert.deepEqual(actionFindings(text).map((f) => [f.line, f.what]), [[3, '动作 rename 没写 phone 或 desktopOnly']]);
});

test('actions.ts 双端对等：共用操作清单存在、覆盖话题/专项/管家，且桌面与手机入口均引用', () => {
  const actionsPath = path.join(CV, 'actions.ts');
  assert.ok(fs.existsSync(actionsPath), '缺少 cv/actions.ts 共用操作清单');
  const actionsText = fs.readFileSync(actionsPath, 'utf8');
  assert.deepEqual(actionFindings(actionsText), []);
  for (const id of ['topic.rename', 'topic.pin', 'topic.move', 'topic.copyLink', 'project.newTopic', 'project.rename', 'project.avatar', 'butler.newTopic']) {
    assert.match(actionsText, new RegExp(`id\\s*:\\s*['"\`]${id.replace('.', '\\.')}['"\`]`, 'u'), `缺少共用动作 ${id}`);
  }
  const consumers = [
    'SideMenu.tsx',
    'Sidebar.tsx',
    'TopicsPage.tsx',
    'TopicPage.tsx',
    'ProjectPage.tsx',
    'ButlerPage.tsx',
    'MobileLobbyPage.tsx',
    'm/PhoneActionSheet.tsx',
  ];
  for (const rel of consumers) {
    const src = fs.readFileSync(path.join(CV, rel), 'utf8');
    assert.match(src, /from\s+['"]\.\.?\/actions['"]/u, `${rel} 应从 cv/actions.ts 引入共用操作`);
  }
});

test('棘轮：多了算新毛病，少了要收紧基线', () => {
  const base = { breakpoint: { 'cv/a.css': 2 }, vh: { 'cv/b.css': 1 } };
  assert.deepEqual(ratchet({ breakpoint: { 'cv/a.css': 2 }, vh: { 'cv/b.css': 1 } }, base), { more: [], fewer: [] });
  const moved = ratchet({ breakpoint: { 'cv/a.css': 3 }, vh: {} }, base);
  assert.deepEqual(moved.more, [{ rule: 'breakpoint', file: 'cv/a.css', now: 3, base: 2 }]);
  assert.deepEqual(moved.fewer, [{ rule: 'vh', file: 'cv/b.css', now: 0, base: 1 }]);
});

test('网页的样式表和页面代码对得上棘轮基线（tests/golden/phone-rules.json）：只减不增', () => {
  const golden = JSON.parse(fs.readFileSync(GOLDEN, 'utf8'));
  assert.deepEqual(Object.keys(golden.rules).sort(), Object.keys(RULES).sort(), '基线里的规则和 RULES 对不上：跑 --write 重写');
  const findings = allFindings();
  const { more, fewer } = ratchet(counts(findings), golden.rules);
  const lines = more.map(({ rule, file, now, base }) => {
    const here = findings.filter((f) => f.rule === rule && f.file === file).map((f) => `    ${f.file}:${f.line} ${f.what}`);
    const shown = here.length > 12 ? [...here.slice(0, 12), `    …另 ${here.length - 12} 处（--list 看全部）`] : here;
    return `${RULES[rule]}\n  ${file} 现在 ${now} 处，基线 ${base} 处：\n${shown.join('\n')}`;
  });
  assert.equal(lines.length, 0, `比基线多了，新写法要守规则：\n${lines.join('\n')}`);
  const tighter = fewer.map(({ rule, file, now, base }) => `  ${rule} ${file}：${base} → ${now}`);
  assert.equal(tighter.length, 0, `改好了几处，跑 node web/scripts/phone-rules.test.mjs --write 把基线收紧再提交：\n${tighter.join('\n')}`);
});

test('手机两行满宽无字纯图标输入栏、托管水印次行局部避让、桌面专项页头防挤压与新话题下拉热区回归守卫', () => {
  const convCss = fs.readFileSync(path.join(CV, 'm', 'conversation.css'), 'utf8');
  const shellCss = fs.readFileSync(path.join(CV, 'm', 'shell.css'), 'utf8');
  const composerTsx = fs.readFileSync(path.join(CV, 'Composer.tsx'), 'utf8');
  assert.match(composerTsx, /className="mcomp-row1"/u, '手机输入栏首行须为满宽输入行 mcomp-row1');
  assert.match(composerTsx, /className="mcomp-row2"/u, '手机输入栏次行须为工具与纯图标动作行 mcomp-row2');
  assert.doesNotMatch(composerTsx, /className="mcomp-runbar"/u, '不再使用底部额外托槽 mcomp-runbar');
  assert.match(convCss, /\.cv\.m\.has-plat-badge \.mcomp \.mcomp-row2\s*\{[^}]*padding-right:\s*var\(--wm-clear\)/u, '托管态仅次行右端局部避让水印，首行满宽');
  assert.match(shellCss, /\.cv\.m \.lx-scope-sel\s*\{[^}]*min-height:\s*var\(--hit\)[^}]*font-size:\s*var\(--fs-input\)/u, '新话题归属下拉须保 44px 热区与 16px 字号');
  assert.match(shellCss, /\.cv:not\(\.m\) \.hd:has\(\.tabs\) \.goal\s*\{[^}]*flex:\s*1 999 0px/u, '桌面专项页头副文须优先收缩，不压死 h1');
  assert.match(shellCss, /@container \(max-width:\s*960px\)\s*\{[\s\S]*?\.cv:not\(\.m\) \.hd:has\(\.tabs\) \.goal[\s\S]*?display:\s*none/u, '窄桌面专项页头按容器宽度隐藏次要副文保住标题净宽');
});

test('手机底部安全区单次计入守卫：.cv.m .main 归零不与贴底栏双倍叠加，各二级页与抽屉各自只算一次 --sa-b', () => {
  const readCss = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');
  const parseDecls = (rel) => {
    const root = postcss.parse(readCss(rel), { from: `cv/${rel}` });
    const rows = [];
    root.walkRules((rule) => {
      if (inKeyframes(rule)) return;
      const d = declsOf(rule);
      const layer = ancestors(rule).find((p) => p.type === 'atrule' && p.name === 'layer')?.params.trim() ?? '';
      for (const sel of fullSelectors(rule)) rows.push({ layer, sel: sel.trim(), decls: d });
    });
    return rows;
  };
  const findRule = (rows, layer, sel) => rows.find((r) => r.layer === layer && r.sel === sel);

  const shellRows = parseDecls('m/shell.css');
  const primRows = parseDecls('m/primitives.css');
  const convRows = parseDecls('m/conversation.css');
  const v4Rows = parseDecls('m/mobile-v4.css');
  const briefRows = parseDecls('m/project-brief.css');
  const imRows = parseDecls('imChat.css');
  const noteRows = parseDecls('notes.css');

  // 1. 主区底留白恒为 0：杜绝 .notabs 二级页与 .mdock / .pj-ended-bar / .im-composer-dock 叠加双份 var(--sa-b)
  const mainRule = findRule(shellRows, 'phone', '.cv.m .main');
  assert.ok(mainRule, 'm/shell.css 须在 @layer phone 定义 .cv.m .main');
  assert.equal(mainRule.decls['padding-bottom'], '0', '.cv.m .main 的 padding-bottom 必须为 0，由各页底栏或滚动容器承接单份 var(--sa-b)');

  // 2. 贴底栏（对话输入、只读群底条、已结束专项底条、一级两标签底栏、IM 输入底座）各自计入一次 var(--sa-b)
  const mdock = findRule(convRows, 'phone', '.cv.m .mdock');
  assert.match(mdock?.decls.padding ?? '', /var\(--sa-b\)/u, '.cv.m .mdock 须贴底承接一次 var(--sa-b)');
  const gro = findRule(convRows, 'phone', '.cv.m .g-ro');
  assert.match(gro?.decls.margin ?? '', /var\(--sa-b\)/u, '.cv.m .g-ro 只读底栏须承接一次 var(--sa-b)');
  const endedBar = findRule(v4Rows, 'phone', '.cv.m .pj-ended-bar');
  assert.match(endedBar?.decls.padding ?? '', /var\(--sa-b\)/u, '.cv.m .pj-ended-bar 须贴底承接一次 var(--sa-b)');
  const tabbar = findRule(v4Rows, 'phone', '.cv.m .m-tabbar');
  assert.match(tabbar?.decls.padding ?? '', /var\(--sa-b\)/u, '.cv.m .m-tabbar 须承接一次 var(--sa-b)');
  const imDock = findRule(imRows, 'phone', '.cv.m .im-composer-dock');
  assert.match(imDock?.decls.padding ?? '', /var\(--sa-b\)/u, '.cv.m .im-composer-dock 须承接一次 var(--sa-b)');

  // 3. 新话题表单内的 .lx-newbox .mdock 不是贴底栏，必须清零内边距与底色；安全区只算在 .lx-page-in 上
  const lxDock = findRule(shellRows, 'phone', '.cv.m .lx-newbox .mdock');
  assert.equal(lxDock?.decls.padding, '0', '.lx-newbox .mdock 不得在表单中部保留 --sa-b 留白');
  assert.equal(lxDock?.decls.background, 'transparent');
  assert.match(findRule(shellRows, 'phone', '.cv.m .lx-page-in')?.decls['padding-bottom'] ?? '', /var\(--sa-b\)/u);
  assert.equal(findRule(shellRows, 'phone', '.cv.m .lx-page')?.decls['padding-bottom'], '0');

  // 4. 二级滚动页各自承接一次 var(--sa-b)，且不在嵌套容器里双份叠加
  for (const sel of ['.cv.m .tl-page', '.cv.m .pl-page', '.cv.m .pm-scroll', '.cv.m.notabs .scroll']) {
    const r = findRule(shellRows, 'phone', sel);
    assert.match(r?.decls['padding-bottom'] ?? '', /var\(--sa-b\)/u, `${sel} 须承接一次 var(--sa-b)`);
  }
  assert.match(findRule(primRows, 'phone', '.cv.m.notabs .scroll')?.decls['padding-bottom'] ?? '', /var\(--sa-b\)/u);
  assert.match(findRule(shellRows, 'phone', '.cv.m .st-wrap')?.decls['padding-bottom'] ?? '', /var\(--sa-b\)/u);
  for (const inner of ['.cv.m .st-wrap .shome', '.cv.m .st-wrap .st-in', '.cv.m .st-wrap .st-in.st-flat']) {
    const pb = findRule(shellRows, 'phone', inner)?.decls['padding-bottom'] ?? '';
    assert.ok(pb && !pb.includes('--sa-b'), `${inner} 不得与外层 .st-wrap 重复叠加 var(--sa-b)`);
  }
  // 看板有 .m-tabbar、专项简报/子话题由 project-brief.css 承接，m/shell.css 不再重复设置其底留白
  for (const skip of ['.cv.m .nb-scroll', '.cv.m .bo-page', '.cv.m .a-prmob']) {
    assert.equal(findRule(shellRows, 'phone', skip), undefined, `m/shell.css 不应再覆盖 ${skip}`);
  }
  assert.match(findRule(briefRows, 'phone', '.cv.m .bo-grid')?.decls.padding ?? '', /var\(--sa-b\)/u);
  assert.match(findRule(briefRows, 'phone', '.cv.m .a-prmob')?.decls['padding-bottom'] ?? '', /var\(--sa-b\)/u);
  assert.match(findRule(imRows, 'phone', '.cv.m .im-list-scroll')?.decls['padding-bottom'] ?? '', /var\(--sa-b\)/u);

  // 5. 抽屉：Sheet 自身带单份 --sa-b；NoteSheet 清零外层 padding-bottom 并由内部滚动区与评论底栏承接单份 --sa-b
  assert.match(findRule(primRows, 'ui', '.cv .m-sheet')?.decls.padding ?? '', /var\(--sa-b\)/u);
  assert.equal(findRule(noteRows, 'phone', '.cv .note-msheet')?.decls['padding-bottom'], '0');
  assert.match(findRule(noteRows, 'phone', '.cv .nr-body.is-mobile .nr-read-scroll')?.decls.padding ?? '', /var\(--sa-b\)/u);
  assert.match(findRule(noteRows, 'phone', '.cv .nr-body.is-mobile .nr-cmt-foot')?.decls.padding ?? '', /var\(--sa-b\)/u);
});
