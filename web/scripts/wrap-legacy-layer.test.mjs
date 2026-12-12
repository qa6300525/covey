// 旧样式表整个包进 @layer legacy（手机端重构第 1 批，scripts/wrap-legacy-layer.cjs）：名单里的文件怎么包、哪些不动、名单和 cv/ 对得上。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

const require = createRequire(import.meta.url);
const wrapLegacyLayer = require('./wrap-legacy-layer.cjs');
const hoverOnly = require('./hover-only.cjs');
const { LEGACY, legacyName } = wrapLegacyLayer;
const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '..', 'client', 'src');
const at = (name) => path.join(SRC, name);
// 比较时去掉所有空白：插件输出的换行、缩进和规则无关
const squash = (s) => s.replace(/\s+/gu, '');
const run = async (css, from, plugins = [wrapLegacyLayer]) => squash((await postcss(plugins).process(css, { from })).css);

test('名单里的文件整个包进 @layer legacy：@media、嵌套、@keyframes、@font-face 和先后都原样', async () => {
  const css = ['/* 头注释 */', '@font-face{font-family:"X";src:url(./x.woff2)}', '.cv{ --a:1px; & .b{color:red} }',
    '@media (max-width:767px){.cv .c{padding:0}}', '@keyframes k{from{opacity:0}to{opacity:1}}', '.cv .d{animation:k .2s}'].join('\n');
  assert.equal(await run(css, at('cv/table.css')), squash(`@layer legacy{${css}}`));
});

test('不在名单里的样式表不动：新样式表、cv/m/ 下的、入口 index.css、没有来源的', async () => {
  const css = '@layer phone{.cv.m .x{color:red}}';
  for (const from of [at('cv/tokens.css'), at('cv/m/primitives.css'), at('index.css'), undefined]) {
    assert.equal(await run(css, from), squash(css));
  }
  assert.equal(await run('.a{color:red}', at('cv/new-thing.css')), squash('.a{color:red}'));
});

test('Vite 给的路径带 ?query 也认得', async () => {
  assert.equal(legacyName(`${at('cv/composer.css')}?used`), 'cv/composer.css');
  assert.equal(legacyName(at('cv/composer.css')), 'cv/composer.css');
  assert.equal(legacyName(at('cv/layers.css')), null);
  assert.equal(legacyName(undefined), null);
});

test('@charset、@import 只能在最外层：留在外面，其余包进去；空文件不动', async () => {
  const css = '@charset "utf-8";\n@import "./x.css";\n.a{color:red}';
  assert.equal(await run(css, at('cv/table.css')), squash('@charset "utf-8"; @import "./x.css"; @layer legacy{.a{color:red}}'));
  assert.equal(await run('', at('cv/table.css')), '');
  assert.equal(await run('@import "./x.css";', at('cv/table.css')), squash('@import "./x.css";'));
});

test('名单里的文件自己写了 @layer 就报错：包进去会变成 legacy 下面的子层', async () => {
  await assert.rejects(postcss([wrapLegacyLayer]).process('@layer phone{.a{color:red}}', { from: at('cv/table.css') }).async(),
    /cv\/table\.css.*不能自己写 @layer/u);
});

test('和悬停插件一起按 postcss.config.js 的先后跑：包进 hover:hover 的规则也在 legacy 里', async () => {
  const out = await run('.row:hover{background:red}\n.row{color:blue}', at('cv/table.css'), [hoverOnly, wrapLegacyLayer]);
  assert.equal(out, squash('@layer legacy{ @media (hover:hover){ .row:hover{background:red} } .row{color:blue} }'));
  const config = fs.readFileSync(path.resolve(HERE, '..', 'postcss.config.js'), 'utf8');
  const order = [...config.matchAll(/require\('([^']+)'\)/gu)].map((m) => m[1]);
  // 包层（legacy + 第三方依赖）在别的插件后面，只排在写层序声明的插件（layer-order.cjs，声明要留在层外面）前面
  assert.deepEqual(
    order.slice(-3),
    ['./scripts/wrap-legacy-layer.cjs', './scripts/wrap-vendor-layer.cjs', './scripts/layer-order.cjs'],
    `postcss.config.js 的插件先后不对（现在是 ${order.join('、')}）`,
  );
});

test('名单和 cv/ 对得上：每个名字都有文件，没有重复，只减不增', () => {
  const missing = LEGACY.filter((name) => !fs.existsSync(at(name)));
  assert.deepEqual(missing, [], '名单里的文件不在了：从 LEGACY 里删掉');
  assert.equal(new Set(LEGACY).size, LEGACY.length);
  assert.ok(LEGACY.length <= 57, `旧样式表名单只减不增（第 1 批定下 57 个，现在 ${LEGACY.length} 个）：新样式表自己写 @layer`);
});

test('编辑器的基础样式也在层里：tiptap 那段原样放在 editor-base.css 的 base 层，每个 useEditor 都关掉 injectCSS', () => {
  const strip = (css) => squash(css.replace(/\/\*[\s\S]*?\*\//gu, ''));
  const upstream = /export const style = `([\s\S]*?)`/u.exec(fs.readFileSync(path.resolve(HERE, '..', 'node_modules', '@tiptap', 'core', 'src', 'style.ts'), 'utf8'))[1];
  const ours = postcss.parse(fs.readFileSync(at('cv/editor-base.css'), 'utf8')).nodes.find((n) => n.type !== 'comment');
  assert.equal(ours.type === 'atrule' && `${ours.name} ${ours.params}`, 'layer base');
  assert.equal(strip(ours.nodes.map(String).join('')), strip(upstream), '升级 tiptap 以后它的基础样式变了：照 @tiptap/core 的 src/style.ts 重抄 editor-base.css');
  const files = fs.readdirSync(at('cv'), { recursive: true }).filter((f) => /\.tsx?$/u.test(f));
  for (const file of files) {
    const text = fs.readFileSync(at(`cv/${file}`), 'utf8');
    const editors = (text.match(/\buseEditor\(/gu) || []).length;
    if (!editors) continue;
    assert.equal((text.match(/\binjectCSS: false\b/gu) || []).length, editors, `cv/${file} 的 useEditor 要写 injectCSS: false（基础样式在 editor-base.css）`);
    assert.match(text, /import '\.\/editor-base\.css';/u, `cv/${file} 要引入 editor-base.css`);
  }
});
