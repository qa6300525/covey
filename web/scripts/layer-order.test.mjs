// 样式层的先后与零顶层未进层校验：每张样式表开头写上 layers.css 那句声明（scripts/layer-order.cjs），
// 第三方未进层 CSS 统一包进 @layer components（scripts/wrap-vendor-layer.cjs），构建末尾按浏览器规则核查（vite-layer-order.ts）。
// 跑：npm run test:layerorder
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import {
  DECLARED,
  headSheets,
  layerProblems,
  layersIn,
  unlayeredResets,
  unlayeredRules,
  wrapSonnerRuntimeCss,
} from '../vite-layer-order.ts';

const require = createRequire(import.meta.url);
const layerOrder = require('./layer-order.cjs');
const wrapLegacyLayer = require('./wrap-legacy-layer.cjs');
const wrapVendorLayer = require('./wrap-vendor-layer.cjs');
const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(WEB, 'client', 'src');
const read = (rel) => readFileSync(join(WEB, rel), 'utf8');
const STATEMENT = `@layer ${DECLARED.join(',')};`;

// 改前托管构建出来的样子：分块 memoryCenter 的样式表排在主样式表前面，一开头就是 @layer legacy，且带第三方未进层规则
const CHUNK = '@layer legacy{.cv .a-tbadge{box-sizing:border-box;padding:0 6px}}';
const MAIN_UNLAYERED = [
  '@layer antd,components;',
  '@layer properties{*,:before,:after{--tw-x:0}}',
  '@layer theme{:root{--font-sans:system-ui}}',
  '@layer base{*,:after,:before,::backdrop{box-sizing:border-box;border:0 solid;margin:0;padding:0}}',
  '@layer utilities{.flex{display:flex}}',
  ':root{--ud-normal-bg:#fff}',
  '[data-sonner-toast][data-styled=true]{padding:16px}',
  '@layer legacy{.cv .br-card{padding:12px 14px}}',
  '@layer ui,desktop,phone,state;',
].join('');
const MAIN_CLEAN = [
  '@layer properties{*,:before,:after{--tw-x:0}}',
  '@layer theme{:root{--font-sans:system-ui}}',
  '@layer base{*,:after,:before,::backdrop{box-sizing:border-box;border:0 solid;margin:0;padding:0}}',
  '@layer components{:root{--ud-normal-bg:#fff}[data-sonner-toast][data-styled=true]{padding:16px}}',
  '@layer utilities{.flex{display:flex}}',
  '@layer legacy{.cv .br-card{padding:12px 14px}}',
].join('');
const HTML = [
  '<!DOCTYPE html><html><head><meta charset="UTF-8"><style>.boot-ph{position:fixed}</style>',
  '<script type="module" crossorigin src="/assets/index-Dj0kyZJr.js"></script>',
  '<link rel="modulepreload" crossorigin href="/assets/memoryCenter-DRQQNDVP.js">',
  '<link rel="stylesheet" crossorigin href="/assets/memoryCenter-B5P_3Fen.css">',
  '<link rel="stylesheet" crossorigin href="/assets/index-qfZI5jqC.css">',
  '</head><body><div id="root"></div></body></html>',
].join('\n');
const BEFORE = new Map([['assets/memoryCenter-B5P_3Fen.css', CHUNK], ['assets/index-qfZI5jqC.css', MAIN_UNLAYERED]]);
// 改后：每张开头都是完整层序声明，且所有顶层规则都落在受控层内
const AFTER = new Map([
  ['assets/memoryCenter-B5P_3Fen.css', `@layer ${DECLARED.slice(0, DECLARED.indexOf('legacy')).join(',')};${CHUNK}`],
  ['assets/index-qfZI5jqC.css', STATEMENT + MAIN_CLEAN],
]);

test('layers.css 的声明：旧样式表在 Tailwind 和工具包底层后面，新写的各层在它后面，工具类再压过它们、只低于 state', () => {
  assert.deepEqual(DECLARED, ['properties', 'theme', 'base', 'antd', 'components', 'legacy', 'ui', 'desktop', 'phone', 'utilities', 'state']);
  assert.deepEqual(layerOrder.layerNames(read('client/src/cv/layers.css')), DECLARED);
  assert.throws(() => layerOrder.layerNames('.cv{color:red}'), /没有找到/u);
});

test('改前的托管构建：分块样式表先写到 legacy，且存在未进层规则，检查全部拦下来', () => {
  const problems = layerProblems(DECLARED, HTML, BEFORE);
  assert.match(problems[0], /^页面上层的先后是 legacy → antd → components → properties → theme → base → utilities → ui/u);
  assert.match(problems.join('\n'), /assets\/memoryCenter-B5P_3Fen\.css 里层的先后是 legacy，不是 layers\.css 声明的开头一段/u);
  assert.match(problems.join('\n'), /assets\/index-qfZI5jqC\.css 里层的先后是 antd → components → properties/u);
  assert.match(problems.join('\n'), /有 2 条没进 @layer 的顶层规则/u);
});

test('改后：每张样式表开头都是那句声明且零未进层规则，分块样式表怎么排都通过', () => {
  assert.deepEqual(layerProblems(DECLARED, HTML, AFTER), []);
  const swapped = HTML.replace(/(<link rel="stylesheet"[^>]*memoryCenter[^>]*>)\n(<link rel="stylesheet"[^>]*index[^>]*>)/u, '$2\n$1');
  assert.notEqual(swapped, HTML);
  assert.deepEqual(layerProblems(DECLARED, swapped, AFTER), []);
});

test('PostCSS 插件：旧样式表包进 legacy，第三方样式包进 components，声明写在最前面', async () => {
  const run = (css, from) => postcss([wrapLegacyLayer, wrapVendorLayer, layerOrder]).process(css, { from }).then((r) => r.css);
  const legacy = await run('.cv .x{padding:4px}', join(SRC, 'cv', 'table.css'));
  assert.equal(legacy, `@layer ${DECLARED.join(', ')};@layer legacy{.cv .x{padding:4px}}`);
  assert.deepEqual(layersIn(legacy), DECLARED);
  const charset = await run('@charset "utf-8";@layer ui{.cv .y{margin:0}}', join(SRC, 'cv', 'm', 'new.css'));
  assert.match(charset, /^@charset "utf-8";\n?@layer properties, theme, base, antd, components, legacy, ui, desktop, phone, utilities, state;/u);
  // 第三方未进层 CSS（如工具包自带 sonner.css）收进 @layer components，不再压过业务层
  const vendor = await run('[data-sonner-toast]{background:#000}@keyframes k{from{opacity:0}to{opacity:1}}', join(WEB, 'node_modules', '@lark-apaas', 'client-toolkit', 'sonner.css'));
  assert.ok(vendor.startsWith(`@layer ${DECLARED.join(', ')};`));
  assert.equal(unlayeredRules(vendor).length, 0);
  assert.match(vendor, /@layer components\{\[data-sonner-toast\]\{background:#000\}\}/u);
});

test('sonner 运行时样式注入拦截：包裹进声明与 @layer components，非 sonner 模块不动', () => {
  const src = 'function __insertCSS(code) { if (!code) return; }';
  const wrapped = wrapSonnerRuntimeCss(src, '/repo/web/node_modules/sonner/dist/index.mjs');
  assert.ok(wrapped && wrapped.includes('@layer components{') && wrapped.includes(DECLARED.join(',')));
  assert.equal(wrapSonnerRuntimeCss(src, '/repo/web/client/src/cv/Shell.tsx'), null);
});

test('页面上的样式按出现先后读：内联 <style> 和 rel=stylesheet 的 <link>，别的 <link> 不算', () => {
  assert.deepEqual(headSheets(HTML), [
    { css: '.boot-ph{position:fixed}' },
    { href: '/assets/memoryCenter-B5P_3Fen.css' },
    { href: '/assets/index-qfZI5jqC.css' },
  ]);
  assert.deepEqual(layersIn(MAIN_UNLAYERED), ['antd', 'components', 'properties', 'theme', 'base', 'utilities', 'legacy', 'ui', 'desktop', 'phone', 'state']);
  // 嵌在层里的子层不算顶层，@media 里的层照样算
  assert.deepEqual(layersIn('@layer base{@layer inner{a{color:red}}}@media (min-width:1px){@layer phone{a{color:red}}}'), ['base', 'phone']);
});

test('没进层的全局 reset 与任何顶层未进层规则都会被拦下，@keyframes 关键帧不误报', () => {
  assert.deepEqual(unlayeredResets('*{margin:0;padding:0}button,input{padding:0}'), ['*', 'button,input']);
  assert.deepEqual(unlayeredResets('@layer base{*{margin:0;padding:0}}'), []);
  assert.deepEqual(unlayeredResets('.cv .x{padding:0}[data-sonner-toast]{padding:16px}:root{--p:0}body{color:red}'), []);
  assert.deepEqual(unlayeredResets('@keyframes k{from{margin:0}to{margin:4px}}'), []);
  assert.deepEqual(unlayeredRules('@layer ui{.a{color:red}}@keyframes k{from{opacity:0}to{opacity:1}}'), []);
  assert.deepEqual(unlayeredRules('[data-sonner-toast]{background:#000}:root{--a:1}'), ['[data-sonner-toast]', ':root']);
  const withReset = new Map([...AFTER, ['assets/vendor.css', 'html,body{margin:0;padding:0}']]);
  assert.match(layerProblems(DECLARED, HTML, withReset).join('\n'), /assets\/vendor\.css 有没进层的全局 reset（html,body）/u);
  const withLeak = new Map([...AFTER, ['assets/sonner.css', `${STATEMENT}[data-sonner-toast]{background:#000}`]]);
  assert.match(layerProblems(DECLARED, HTML, withLeak).join('\n'), /assets\/sonner\.css 有 1 条没进 @layer 的顶层规则/u);
});

test('layers.css 没写的层会排到 state 后面、压过所有层：拦下来', () => {
  const extra = new Map([...AFTER, ['assets/Settings.css', `${STATEMENT}@layer overrides{.cv .st{padding:0}}`]]);
  assert.match(layerProblems(DECLARED, HTML, extra).join('\n'), /assets\/Settings\.css 用了 layers\.css 没写的层 overrides/u);
});

test('PostCSS 配置里插件先后正确；托管和自托管两份构建配置都挂着构建末尾的检查', () => {
  const pc = read('postcss.config.js');
  assert.ok(pc.indexOf("require('./scripts/wrap-vendor-layer.cjs')") > pc.indexOf("require('./scripts/wrap-legacy-layer.cjs')"));
  assert.ok(pc.indexOf("require('./scripts/layer-order.cjs')") > pc.indexOf("require('./scripts/wrap-vendor-layer.cjs')"));
  assert.doesNotMatch(pc, /\/\/ require\('\.\/scripts\/layer-order\.cjs'\)/u);
  for (const file of ['vite.config.ts', 'vite.selfhost.config.ts']) {
    const src = read(file);
    assert.match(src, /import \{ layerOrder \} from '\.\/vite-layer-order';/u, file);
    assert.match(src, /plugins: \[[^\]]*layerOrder\(\)[^\]]*\]/u, file);
  }
});

test('index.html 内联冷启骨架样式不插入 @layer，托管构建 clean-css 压缩后保留 .boot-ph 基础规则', async () => {
  const CleanCSS = require('clean-css');
  const indexHtml = read('client/index.html');
  const styleMatch = /<style>([\s\S]*?)<\/style>/u.exec(indexHtml);
  assert.ok(styleMatch, 'client/index.html 存在冷启骨架 <style>');
  const inlineOut = (await postcss([wrapLegacyLayer, wrapVendorLayer, layerOrder]).process(
    styleMatch[1],
    { from: join(WEB, 'client', 'index.html?html-proxy&inline-css&index=0.css') },
  )).css;
  assert.doesNotMatch(inlineOut, /@layer\b/u, 'HTML 内联 <style> 不得被插入 @layer 声明');
  const minified = new CleanCSS().minify(inlineOut);
  assert.match(minified.styles, /\.boot-ph\{[^}]*position:fixed[^}]*display:flex/u, 'clean-css 压缩后必须保留完整的 .boot-ph 基础规则');
  // layerProblems 也应拦截误插入 @layer 的内联 <style>
  const badHtml = HTML.replace('<style>.boot-ph{position:fixed}</style>', `<style>${STATEMENT}.boot-ph{position:fixed}</style>`);
  const probs = layerProblems(DECLARED, badHtml, AFTER);
  assert.ok(probs.some((m) => m.includes('内联 <style>')), '内联 <style> 含 @layer 时构建门禁必须拦下');
});
