// components/ui 的底座：动效原语的算法、切深浅色那一帧、令牌与 Tailwind 映射对得上、弹层都挂 .cv 且失活就关、ui.css 都进层且有减弱动效降级、
// 排版插件的 .prose 挪进 components 层。纯函数和源码检查，不起浏览器。
// 跑：npm run test:uikit
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import {
  AUTO_FOLD_MS,
  THEME_SWITCHING,
  countText,
  glideOffset,
  odometerParts,
  segmentedPick,
  slideDirection,
  switchTheme,
} from '../client/src/components/ui/logic.ts';
import { cn } from '../client/src/components/ui/cn.ts';
import { TOPIC_COLORS, topicColor, topicIndex } from '../client/src/cv/look.gen.ts';

const require = createRequire(import.meta.url);
const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const UI = join(WEB, 'client', 'src', 'components', 'ui');
const read = (...parts) => readFileSync(join(WEB, ...parts), 'utf8');
const readUi = (name) => readFileSync(join(UI, name), 'utf8');
const OVERLAYS = ['popover.tsx', 'menu.tsx', 'select.tsx', 'dialog.tsx', 'drawer.tsx', 'tooltip.tsx'];

test('动效原语的算法：滑块停的位置、翻题方向、里程表拆位、分段选择不取消、计数封顶、自动收起 2.6 秒', () => {
  assert.equal(glideOffset(140.4, 100, 0), 40);
  assert.equal(glideOffset(100, 100, 260), 260, '容器滚过以后加上滚过的');
  assert.equal(slideDirection(0, 1), 'up');
  assert.equal(slideDirection(2, 1), 'down');
  assert.deepEqual(odometerParts('2/3'), [{ digit: 2 }, { text: '/' }, { digit: 3 }]);
  assert.deepEqual(odometerParts(10), [{ digit: 1 }, { digit: 0 }]);
  assert.equal(segmentedPick(['all', 'wait'], 'all'), 'wait', '点了另一项');
  assert.equal(segmentedPick([], 'all'), null, '再点已选中的那项不取消');
  assert.equal(segmentedPick(['all'], 'all'), null);
  assert.equal(countText(7), '7');
  assert.equal(countText(100), '99+');
  assert.equal(countText(0), '0');
  assert.equal(AUTO_FOLD_MS, 2600);
});

/** 假的 document / window：记 <html> 上的类、读样式次数和排队的动画帧 */
function fakeDom({ reduced = false } = {}) {
  const classes = new Set();
  const frames = [];
  const seen = [];
  const saved = { document: globalThis.document, window: globalThis.window, getComputedStyle: globalThis.getComputedStyle, requestAnimationFrame: globalThis.requestAnimationFrame };
  const root = { classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) } };
  globalThis.document = { documentElement: root };
  globalThis.window = { matchMedia: (q) => ({ matches: reduced && q.includes('reduce') }) };
  globalThis.getComputedStyle = () => ({ getPropertyValue: (name) => { seen.push([...classes]); return name; } });
  globalThis.requestAnimationFrame = (fn) => { frames.push(fn); return frames.length; };
  const flush = () => { while (frames.length) frames.shift()(); };
  const restore = () => Object.assign(globalThis, saved);
  return { classes, seen, flush, restore };
}

test('切深浅色一帧：换的时候 <html> 上挂着 theme-switching 并当场算一次样式，两帧后摘掉；apply 抛错也摘；减弱动效时不挂', () => {
  const dom = fakeDom();
  try {
    let during = null;
    switchTheme(() => { during = dom.classes.has(THEME_SWITCHING); });
    assert.equal(during, true, '换主题时所有过渡已经停住');
    assert.deepEqual(dom.seen, [[THEME_SWITCHING]], '换完当场读一次样式，浏览器在这一帧算完');
    assert.equal(dom.classes.has(THEME_SWITCHING), true, '这一帧还挂着');
    dom.flush();
    assert.equal(dom.classes.has(THEME_SWITCHING), false, '画完以后摘掉');
    assert.throws(() => switchTheme(() => { throw new Error('坏了'); }), /坏了/u);
    dom.flush();
    assert.equal(dom.classes.has(THEME_SWITCHING), false, '出错也不会一直停着过渡');
  } finally {
    dom.restore();
  }
  const quiet = fakeDom({ reduced: true });
  try {
    let ran = false;
    switchTheme(() => { ran = true; });
    assert.equal(ran, true);
    assert.equal(quiet.classes.has(THEME_SWITCHING), false);
  } finally {
    quiet.restore();
  }
});

/** tokens.css 里某个选择器上定义的变量 */
function tokensOn(css, selector) {
  const out = new Map();
  postcss.parse(css).walkDecls((d) => {
    if (d.prop.startsWith('--') && d.parent?.selector?.replace(/\s+/gu, ' ') === selector) out.set(d.prop, d.value);
  });
  return out;
}

test('方案 A v2 令牌：深浅两套名字一样多，轻彩 T 号 12 组齐全，Tailwind 的映射和 cn 的登记都对得上', () => {
  const tokens = read('client', 'src', 'cv', 'tokens.css');
  const ui = (map) => [...map.keys()].filter((k) => k.startsWith('--ui-')).sort();
  const dark = ui(tokensOn(tokens, '.cv'));
  const light = ui(tokensOn(tokens, '.cv.light'));
  assert.ok(dark.length > 60, `深色 --ui-* 令牌 ${dark.length} 个`);
  assert.deepEqual(light, dark, '每个令牌深浅都有值');
  for (let i = 0; i < 12; i += 1) {
    assert.ok(dark.includes(`--ui-tid-${i}-bg`) && dark.includes(`--ui-tid-${i}-fg`), `第 ${i} 组轻彩 T 号`);
  }
  const root = tokensOn(tokens, ':root');
  for (const name of ['--ui-r-ctl', '--ui-ctl-md', '--ui-ease', '--ui-dur-glide', '--ui-dur-fold', '--ui-dur-slide', '--ui-dur-pop', '--ui-stagger', '--z-popover', '--z-tooltip']) {
    assert.ok(root.has(name), `:root 上有刻度 ${name}`);
  }
  const theme = read('client', 'src', 'tailwind-theme.css');
  const mapped = [...theme.matchAll(/--(color|shadow|radius|ease)-([\w-]+):\s*var\((--ui-[\w-]+)\)/gu)];
  assert.ok(mapped.length >= 40, `接进 Tailwind 的令牌 ${mapped.length} 个`);
  const cnSrc = readUi('cn.ts');
  for (const [, kind, name, source] of mapped) {
    assert.ok(source.startsWith('--ui-r-') || source.startsWith('--ui-ease') ? root.has(source) : dark.includes(source), `${kind}-${name} 读的 ${source} 在 tokens.css 里`);
    assert.match(cnSrc, new RegExp(`'${name}'`, 'u'), `cn.ts 登记了 ${kind} 类名 ${name}`);
  }
  assert.doesNotMatch(theme, /--background:\s*#/u, 'tailwind-theme.css 不再另存一份色板');
});

test('令牌在深浅两套里都解得开：.cv 上 var() 引到的令牌，浅色（.cv.light 加 .cv、:root）和深色（.cv:not(.light) 加 .cv、:root）都有定义', () => {
  // :root 上不再有夜航那套兜底值：以前浅色下 --read 读的 --lk-read 是从 :root 继承来的，删了兜底就要在 .cv.light 上补齐
  const tokens = read('client', 'src', 'cv', 'tokens.css');
  const root = tokensOn(tokens, ':root');
  const cv = tokensOn(tokens, '.cv');
  const dark = new Set([...root.keys(), ...cv.keys(), ...tokensOn(tokens, '.cv:not(.light)').keys()]);
  const light = new Set([...root.keys(), ...cv.keys(), ...tokensOn(tokens, '.cv.light').keys(), ...tokensOn(tokens, 'html[data-theme="light"], .cv.light').keys()]);
  for (const [name, value] of cv) {
    for (const m of value.matchAll(/var\((--[\w-]+)\)/gu)) {
      assert.ok(dark.has(m[1]), `深色下 ${name} 读的 ${m[1]} 没有定义`);
      assert.ok(light.has(m[1]), `浅色下 ${name} 读的 ${m[1]} 没有定义`);
    }
  }
  assert.doesNotMatch(read('client', 'src', 'cv', 'look.gen.css'), /:root\{/u, 'look.gen.css 不再往 :root 写夜航值');
});

test('轻彩 T 号与身份色同一个取法：号码 × 5 模 12，相邻号码不同色，没有号码是 -1', () => {
  assert.equal(topicIndex(1960), (1960 * 5) % 12);
  assert.equal(topicColor(1960), TOPIC_COLORS[topicIndex(1960)]);
  assert.notEqual(topicIndex(7), topicIndex(8));
  assert.equal(topicIndex(null), -1);
  assert.equal(topicIndex(0), -1);
  assert.equal(topicColor(undefined), null);
});

test('弹层都挂在 .cv 里、所在页失活就关；Select 关掉 Base UI 自带的没进层 <style>', () => {
  for (const name of OVERLAYS) {
    const src = readUi(name);
    assert.match(src, /container=\{cvContainer\}/u, `${name} 的 Portal 挂 .cv`);
    assert.match(src, /usePaneClose(?:<[^>]*>)?\(/u, `${name} 失活就关`);
    assert.match(src, /actionsRef=\{pane\.actionsRef\}/u, `${name} 把关闭动作接到 Base UI`);
    assert.doesNotMatch(src, /open=\{pane\./u, `${name} 不替调用方接管 open`);
    assert.doesNotMatch(src, /document\.body/u, `${name} 不挂 body`);
  }
  const portal = readUi('portal.ts');
  assert.match(portal, /usePaneActive\(\)/u, '读保活池的激活状态');
  assert.match(portal, /if \(!active && isOpen\.current\) ref\.current\?\.close\(\);/u, '失活时用 Base UI 的 close() 关，调用方的 onOpenChange(false) 照常被调到');
  const select = readUi('select.tsx');
  assert.match(select, /<CSPProvider disableStyleElements>/u);
  assert.match(select, /alignItemWithTrigger=\{false\}/u);
});

test('components/ui 的样式：ui.css 只写 ui 和 state 两层、零裸色值、每个动效都有减弱动效降级；组件文件不写裸色值', () => {
  const css = readUi('ui.css');
  const root = postcss.parse(css);
  const layers = [];
  root.each((node) => {
    if (node.type === 'comment') return;
    assert.equal(node.type, 'atrule', '最外层只有 @layer');
    assert.equal(node.name, 'layer');
    layers.push(node.params);
  });
  assert.deepEqual(layers, ['ui', 'state']);
  root.walkDecls((d) => assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `${d.prop}: ${d.value} 写了裸色值`));
  const reduced = [];
  root.walkAtRules('media', (at) => {
    if (at.params.includes('prefers-reduced-motion')) at.walkRules((r) => reduced.push(...r.selectors));
  });
  const moving = new Set();
  root.walkDecls(/^(transition|animation)$/u, (d) => {
    if (d.parent.parent?.params?.includes?.('prefers-reduced-motion') || /none/u.test(d.value)) return;
    for (const sel of d.parent.selectors) moving.add(sel.replace(/\[[^\]]*\]/gu, '').replace(/::?[\w-]+/gu, '').trim());
  });
  for (const sel of moving) {
    if (sel.startsWith('.theme-switching')) continue;
    assert.ok(reduced.some((r) => r.replace(/\[[^\]]*\]/gu, '').trim() === sel), `${sel} 有减弱动效降级`);
  }
  assert.match(css, /@layer state \{[\s\S]*\.theme-switching \*[\s\S]*transition: none !important/u);
  for (const name of readdirSync(UI).filter((f) => f.endsWith('.tsx'))) {
    assert.doesNotMatch(readUi(name), /#[0-9a-f]{6}\b|\brgba?\(/iu, `${name} 不写裸色值，用令牌类`);
  }
});

test('排版插件的 .prose 一族挪进 components：工具类排到旧样式表上面以后，回答正文的排版仍由 Covey 的样式表说了算', async () => {
  const proseLayer = require('./prose-layer.cjs');
  const css = [
    '@layer utilities{',
    '.prose{color:var(--tw-prose-body);max-width:65ch}',
    '.prose :where(p):not(:where([class~=not-prose] *)){margin-top:1.25em}',
    '.dark\\:prose-invert:is(.dark *){--tw-prose-body:#fff}',
    '.max-w-none{max-width:none}',
    '.prose-x,.flex{display:flex}',
    '@supports (color:color-mix(in lab,red,red)){.prose{--tw-prose-kbd-shadows:red}}',
    '@media (width>=40rem){.sm\\:flex{display:flex}}',
    '}',
  ].join('');
  const out = (await postcss([proseLayer]).process(css, { from: undefined })).css;
  const where = {};
  postcss.parse(out).walkRules((r) => {
    let p = r.parent;
    while (p && !(p.type === 'atrule' && p.name === 'layer')) p = p.parent;
    where[r.selector] = p?.params;
  });
  assert.equal(where['.prose'], 'components');
  assert.equal(where['.prose :where(p):not(:where([class~=not-prose] *))'], 'components');
  assert.equal(where['.dark\\:prose-invert:is(.dark *)'], 'components');
  assert.equal(where['.max-w-none'], 'utilities', '真正的工具类留在 utilities，照旧压过 .prose');
  assert.equal(where['.prose-x,.flex'], 'utilities', '混着别的类的不动');
  assert.equal(where['.sm\\:flex'], 'utilities');
  assert.match(out, /@layer components\{[^@]*@supports[^}]*\{\.prose\{--tw-prose-kbd-shadows:red\}\}/u, '只有 .prose 的条件块整块挪走');
  assert.match(read('postcss.config.js'), /tailwindcss\/postcss'\),[\s\S]*prose-layer\.cjs'\),[\s\S]*layer-order\.cjs'\)/u, '排在 Tailwind 后面、层序声明前面');
});

test('依赖：装了官方 Base UI，去掉没人用的 next-themes 和 echarts-for-react，图解二期在用的 echarts 留着', () => {
  const pkg = JSON.parse(read('package.json'));
  const all = { ...pkg.dependencies, ...pkg.devDependencies };
  assert.match(all['@base-ui/react'] ?? '', /^\d+\.\d+\.\d+$/u, 'Base UI 钉死版本');
  assert.equal(all['next-themes'], undefined);
  assert.equal(all['echarts-for-react'], undefined);
  assert.ok(all.echarts, 'echarts 留着');
});

test('StatusBadge 只在挂载后状态真实变化时触发 .ui-pop，初挂/重挂不跳动，播完即清理', () => {
  const src = readUi('badge.tsx');
  assert.match(src, /const \[popping, setPopping\] = React\.useState<boolean>\(false\)/u, '初挂默认不带 .ui-pop');
  assert.match(src, /if \(prevStatus !== status\)/u, '只在状态变化时触发');
  assert.match(src, /if \(!prefersReducedMotion\(\)\)/u, '减弱动效时不触发');
  assert.match(src, /key=\{popSeq\}/u, '用变化序号作为 key，避免初挂跳动');
  assert.match(src, /onAnimationEnd=\{\(\) => setPopping\(false\)\}/u, '动画播完立即摘掉 .ui-pop');
  assert.match(src, /window\.setTimeout\(\(\) => setPopping\(false\), 360\)/u, '超时兜底清理 .ui-pop');
});

test('全站所有样式表引用的 --ui-* 变量必须在 tokens.css 中定义（深浅两套齐全，零未定义令牌）', () => {
  const tokens = read('client', 'src', 'cv', 'tokens.css');
  const root = tokensOn(tokens, ':root');
  const dark = tokensOn(tokens, '.cv');
  const light = tokensOn(tokens, '.cv.light');
  const defined = new Set([...root.keys()]);
  for (const k of dark.keys()) {
    if (light.has(k)) defined.add(k);
  }
  const srcDir = join(WEB, 'client', 'src');
  const cssFiles = readdirSync(srcDir, { recursive: true })
    .filter((f) => typeof f === 'string' && f.endsWith('.css'))
    .sort();
  const missing = [];
  for (const rel of cssFiles) {
    const css = readFileSync(join(srcDir, rel), 'utf8');
    postcss.parse(css).walkDecls((d) => {
      for (const m of d.value.matchAll(/var\(\s*(--ui-[\w-]+)\b/gu)) {
        if (!defined.has(m[1])) missing.push(`${rel}: ${m[1]} (${d.prop})`);
      }
    });
  }
  assert.deepEqual(missing, [], `存在未定义的 --ui-* 令牌引用：\n${missing.join('\n')}`);
});

test('四个既有全屏灯箱统一迁移到 Base UI Dialog 并挂进 .cv，不直挂 document.body', () => {
  const dialog = readUi('dialog.tsx');
  assert.match(dialog, /export function DialogFullscreenContent/u);
  assert.match(dialog, /aria-modal="true"/u);
  for (const name of ['AvatarLightbox.tsx', 'DraftLightbox.tsx', 'ImageAnnotator.tsx', 'TurnImages.tsx']) {
    const src = read('client', 'src', 'cv', name);
    assert.match(src, /<Dialog\b/u, `${name} 使用 Base UI Dialog`);
    assert.match(src, /<DialogFullscreenContent\b/u, `${name} 使用 DialogFullscreenContent`);
    assert.doesNotMatch(src, /createPortal\s*\(/u, `${name} 不再手写 createPortal`);
    assert.doesNotMatch(src, /container=\{document\.body\}/u, `${name} 不直挂 document.body`);
  }
});

/** 递归列出目录下所有 .tsx 文件路径（相对 web/） */
function listTsx(relDir) {
  const out = [];
  for (const entry of readdirSync(join(WEB, relDir), { withFileTypes: true })) {
    const rel = `${relDir}/${entry.name}`;
    if (entry.isDirectory()) out.push(...listTsx(rel));
    else if (entry.name.endsWith('.tsx')) out.push(rel);
  }
  return out.sort();
}

/** 提取指定 JSX 开头标签的完整属性段（正确跳过 {...} 表达式和引号内的 >） */
function extractOpeningTags(src, tagNames) {
  const tags = [];
  const headRe = new RegExp(`<(${tagNames.join('|')})(?=[\\s/>])`, 'gu');
  for (const m of src.matchAll(headRe)) {
    let i = m.index + m[0].length;
    let brace = 0;
    let quote = '';
    while (i < src.length) {
      const ch = src[i];
      if (quote) {
        if (ch === '\\') { i += 2; continue; }
        if (ch === quote) quote = '';
      } else if (ch === '"' || ch === "'" || ch === '`') {
        quote = ch;
      } else if (ch === '{') {
        brace += 1;
      } else if (ch === '}') {
        brace = Math.max(0, brace - 1);
      } else if (ch === '>' && brace === 0) {
        tags.push({ name: m[1], attrs: src.slice(m.index + m[0].length, i) });
        break;
      }
      i += 1;
    }
  }
  return tags;
}

test('Base UI 浮层底座锁定文档流定位，且全站 PopoverContent/MenuContent/SelectContent/Tooltip 与 portal 浮层无旧定位冲突', () => {
  // 1. floatingPopup 与四个 Base UI 浮层组件末尾都通过 @layer utilities 锁定 relative inset-auto，调用方传定位工具类也会被尾锁清除
  const popoverSrc = readUi('popover.tsx');
  const floatingMatch = /export const floatingPopup = cn\(([\s\S]*?)\);/u.exec(popoverSrc);
  assert.ok(floatingMatch, 'popover.tsx 存在 floatingPopup');
  assert.match(floatingMatch[1], /\brelative\b/u, 'floatingPopup 须锁定 relative，防止旧样式把 Popup 拉出 Positioner 文档流');
  assert.match(floatingMatch[1], /\binset-auto\b/u, 'floatingPopup 须锁定 inset-auto，清掉旧样式残留的 top/right/bottom/left');
  for (const name of ['popover.tsx', 'menu.tsx', 'select.tsx']) {
    assert.match(readUi(name), /floatingPopup/u, `${name} 共用 floatingPopup`);
  }
  for (const [name, tag] of [
    ['popover.tsx', 'BasePopover.Popup'],
    ['menu.tsx', 'BaseMenu.Popup'],
    ['select.tsx', 'BaseSelect.Popup'],
    ['tooltip.tsx', 'BaseTooltip.Popup'],
  ]) {
    const popupTags = extractOpeningTags(readUi(name), [tag.replace('.', '\\.')]);
    assert.equal(popupTags.length, 1, `${name} 应含 1 处 <${tag}>`);
    assert.match(popupTags[0].attrs, /className,\s*'relative inset-auto'/u, `${name} 的 <${tag}> 须把 'relative inset-auto' 放在 className 之后封堵尾覆盖`);
  }
  assert.equal(
    cn('absolute fixed top-2 right-0 bottom-4 left-1 inset-x-0 start-2 end-2', 'relative inset-auto'),
    'relative inset-auto',
    'cn 尾锁应彻底剥离调用方误传的全部 Tailwind 定位工具类',
  );

  // 2. layers.css 须保证 utilities 层排在 legacy / ui / desktop / phone 之后，floatingPopup 才能无条件压过旧定位
  const layersCss = read('client', 'src', 'cv', 'layers.css');
  const layerMatch = /@layer\s+([^;]+);/u.exec(layersCss);
  assert.ok(layerMatch, 'layers.css 有层序声明');
  const order = layerMatch[1].split(',').map((s) => s.trim());
  const utilIdx = order.indexOf('utilities');
  assert.ok(utilIdx !== -1, 'layers.css 须声明 utilities 层');
  for (const lower of ['legacy', 'ui', 'desktop', 'phone']) {
    const idx = order.indexOf(lower);
    assert.ok(idx !== -1, `layers.css 须声明 ${lower} 层`);
    assert.ok(utilIdx > idx, `utilities 须排在 ${lower} 之后`);
  }

  // 3. 全站调用 <PopoverContent> / <MenuContent> / <SelectContent> / <Tooltip> 不传覆盖定位的 Tailwind 工具类
  const badPosUtility = /\b(?:absolute|fixed|sticky|static|(?:inset|top|right|bottom|left|start|end)-(?!auto\b)[\w[\]().-]+)\b/u;
  for (const rel of listTsx('client/src')) {
    if (rel.startsWith('client/src/components/ui/')) continue;
    const src = read(rel);
    for (const tag of extractOpeningTags(src, ['PopoverContent', 'MenuContent', 'SelectContent', 'Tooltip'])) {
      const clsMatch = /\bclassName\s*=\s*(?:"([^"]*)"|'([^']*)'|\{([\s\S]*?)\})(?=\s|$)/u.exec(tag.attrs);
      if (!clsMatch) continue;
      const expr = clsMatch[1] ?? clsMatch[2] ?? clsMatch[3] ?? '';
      const literals = clsMatch[3] !== undefined
        ? [...expr.matchAll(/(?:"([^"]*)"|'([^']*)'|`([^`]*)`)/gu)].map((x) => x[1] ?? x[2] ?? x[3] ?? '').join(' ')
        : expr;
      assert.doesNotMatch(literals, badPosUtility, `${rel} 的 <${tag.name}> className 不应传定位覆盖工具类：${literals}`);
    }
  }

  // 4. projectmenu.css 的 .cv .pj-pop 不再自带脱离文档流的绝对定位；SideMenu.tsx 的 3 处 .pj-pop.tp-ctx 照旧走 fixed
  const pjDecl = new Map();
  postcss.parse(read('client', 'src', 'cv', 'projectmenu.css')).walkRules((r) => {
    if (r.selectors.some((s) => s.trim() === '.cv .pj-pop')) {
      r.walkDecls((d) => pjDecl.set(d.prop.toLowerCase(), d.value.trim()));
    }
  });
  assert.equal(pjDecl.get('position'), undefined, 'projectmenu.css 的 .cv .pj-pop 不再写 position: absolute');
  assert.equal(pjDecl.get('top'), undefined, 'projectmenu.css 的 .cv .pj-pop 不再写 top 偏移');
  assert.equal(pjDecl.get('right'), undefined, 'projectmenu.css 的 .cv .pj-pop 不再写 right 偏移');
  const sideMenuDivs = extractOpeningTags(read('client', 'src', 'cv', 'SideMenu.tsx'), ['div'])
    .filter((t) => /\bpj-pop\b[\s\S]*?\btp-ctx\b/u.test(t.attrs));
  assert.equal(sideMenuDivs.length, 3, 'SideMenu.tsx 应含 3 处 .pj-pop.tp-ctx 右键菜单（管家/专项/话题）');
  for (const div of sideMenuDivs) {
    assert.match(div.attrs, /position:\s*['"]fixed['"]/u, `SideMenu.tsx 的 .pj-pop.tp-ctx 须保持 fixed：${div.attrs}`);
  }

  // 5. secondary-compat.css 里全部 *-portal 浮层清掉四向偏移（inset: auto），其中 Base UI 弹窗 .pj-pop.pj-pop-portal 明确 position: relative
  const portalRules = new Map();
  postcss.parse(read('client', 'src', 'cv', 'secondary-compat.css')).walkRules((r) => {
    for (const raw of r.selectors) {
      const sel = raw.replace(/\s+/gu, ' ').trim();
      if (!sel.includes('-portal')) continue;
      const map = portalRules.get(sel) ?? new Map();
      r.walkDecls((d) => map.set(d.prop.toLowerCase(), d.value.trim()));
      portalRules.set(sel, map);
    }
  });
  assert.ok(portalRules.size >= 4, `secondary-compat.css 应覆盖 *-portal 浮层兜底（实际 ${portalRules.size} 类）`);
  for (const [sel, decls] of portalRules) {
    const clearsAll = decls.get('inset') === 'auto'
      || (decls.get('top') === 'auto' && decls.get('right') === 'auto' && decls.get('bottom') === 'auto' && decls.get('left') === 'auto');
    assert.ok(clearsAll, `${sel} 须用 inset: auto 清空全部四向偏移，不能只写 right: auto`);
  }
  const pjPortal = portalRules.get('.cv .pj-pop.pj-pop-portal');
  assert.ok(pjPortal, 'secondary-compat.css 存在 .cv .pj-pop.pj-pop-portal 规则');
  assert.equal(pjPortal.get('position'), 'relative', '.cv .pj-pop.pj-pop-portal 为 Base UI Popover，须锁定 position: relative');

  // 6. desktop-v4.css 中 TopicHeadMore 复用的 .wt-menu.a-hmore-pop 须显式回退文档流定位，同时保留 .wt-menu 的 fixed 给 WorkTabBar/分屏菜单
  const desktopRules = new Map();
  postcss.parse(read('client', 'src', 'cv', 'desktop-v4.css')).walkRules((r) => {
    for (const raw of r.selectors) {
      const sel = raw.replace(/\s+/gu, ' ').trim();
      if (sel === '.cv:not(.m) .wt-menu' || sel === '.cv:not(.m) .wt-menu.a-hmore-pop' || sel === '.cv:not(.m) .tp-ctx') {
        const map = desktopRules.get(sel) ?? new Map();
        r.walkDecls((d) => map.set(d.prop.toLowerCase(), d.value.trim()));
        desktopRules.set(sel, map);
      }
    }
  });
  assert.equal(desktopRules.get('.cv:not(.m) .wt-menu')?.get('position'), 'fixed', '非 Base UI 的 .wt-menu 仍保持 fixed');
  assert.equal(desktopRules.get('.cv:not(.m) .tp-ctx')?.get('position'), 'fixed', '侧栏右键菜单 .tp-ctx 仍保持 fixed');
  assert.equal(desktopRules.get('.cv:not(.m) .wt-menu.a-hmore-pop')?.get('position'), 'relative', 'TopicHeadMore 的 .wt-menu.a-hmore-pop 须锁定 relative');
  assert.equal(desktopRules.get('.cv:not(.m) .wt-menu.a-hmore-pop')?.get('inset'), 'auto', 'TopicHeadMore 的 .wt-menu.a-hmore-pop 须锁定 inset: auto');
});

test('弹层键盘锚定、Dialog 下沉 ui 层、退场透传与窄侧栏/输入焦点/插件作用域回归守卫', () => {
  // 1. 手机底部抽屉视口与遮罩锚定 --app-top / --app-h，且退场期 .ui-drawer 不拦截点击
  const uiCss = readUi('ui.css');
  assert.match(uiCss, /\.cv\.m\s+\.ui-drawer-viewport[\s\S]*?top:\s*var\(--app-top,\s*0px\)[\s\S]*?height:\s*var\(--app-h,\s*100dvh\)/u, '手机 .ui-drawer-viewport 须绑定 --app-top 与 --app-h');
  assert.match(uiCss, /\.ui-drawer\[data-ending-style\][^{]*\{[^}]*pointer-events:\s*none/u, '退场期 .ui-drawer 须设置 pointer-events: none');

  // 2. DialogContent 默认几何与内边距下沉到 @layer ui（.ui-dialog），不用 Tailwind utilities 压死业务覆盖，且锚定 --app-h/--app-top
  const dialogSrc = readUi('dialog.tsx');
  assert.match(uiCss, /\.ui-dialog\b/u, 'ui.css 须定义 .ui-dialog 默认几何规则');
  assert.match(uiCss, /\.ui-dialog\[data-ending-style\][^{]*\{[^}]*pointer-events:\s*none/u, '退场期 .ui-dialog 须设置 pointer-events: none');
  assert.doesNotMatch(dialogSrc, /const SIZE_CLASS\s*=/u, 'DialogContent 尺寸不再写在 utilities 层的 SIZE_CLASS');
  assert.doesNotMatch(dialogSrc, /100dvh/u, 'DialogContent 高度不得写死裸 100dvh，须用 --app-h');
  assert.match(dialogSrc, /data-ending-style:pointer-events-none/u, 'Dialog Popup 退场期须禁止拦截点击');
  assert.match(readUi('popover.tsx'), /data-ending-style:pointer-events-none/u, 'floatingPopup 退场期须禁止拦截点击');

  // 3. ForwardLeadModal 走 noPadding && !hideHeader 时，头部须留内边距、子内容包裹层走 flex-1 min-h-0 防止短屏裁切底部操作栏
  assert.match(dialogSrc, /noPadding\s*\?\s*'[^']*px-5[^']*pt-5/u, 'DialogContent noPadding 且保留默认头部时须补头部内边距');
  assert.match(dialogSrc, /noPadding\s*\?\s*\(\s*<div className="flex min-h-0 flex-1 flex-col overflow-hidden">\{children\}<\/div>/u, 'DialogContent noPadding 且保留默认头部时子容器须可伸缩滚动');

  // 4. 手机选轮次 / 完整表格全屏走 DialogFullscreenContent；排队放大编辑内卡满宽不裁 180px；QuickSwitch 对齐 .qs 类名
  assert.match(read('client', 'src', 'cv', 'ShareModal.tsx'), /<DialogFullscreenContent[\s\S]*?className="shm-mpick"/u, 'ShareModal 手机选轮次页改用 DialogFullscreenContent');
  assert.match(read('client', 'src', 'cv', 'MdTable.tsx'), /DialogFullscreenContent/u, 'MdTable 手机完整表格改用 DialogFullscreenContent');
  const qbCss = read('client', 'src', 'cv', 'queuedBubbles.css');
  assert.match(qbCss, /\.cv\s+\.qbe\.expanded\{[^}]*width:100%/u, '排队放大编辑内卡 .qbe.expanded 须使用 width:100% 避免撑出弹窗被裁');
  const chatCss = read('client', 'src', 'cv', 'chat-v4.css');
  assert.doesNotMatch(chatCss, /\.qs-panel\b/u, 'chat-v4.css 不再保留脱节的死类名 .qs-panel');
  assert.match(chatCss, /\.cv\.m\s+\.qs\b/u, 'chat-v4.css 手机端对齐 .qs 类名');

  // 5. 窄侧栏搜索钮固定 36x36、手机 textarea.cp-lite 去掉原生白框、plugins.css 不再无作用域覆写 .btn.danger / .btn.ghost
  const desktopCss = read('client', 'src', 'cv', 'desktop-v4.css');
  assert.match(desktopCss, /\.cv:not\(\.m\)\s+\.a-side\.mini\s+\.search\s*\{[^}]*flex:\s*none;[^}]*width:\s*36px;[^}]*height:\s*36px;/u, '窄侧栏搜索按钮须固定 flex: none; 36x36');
  const mConvCss = read('client', 'src', 'cv', 'm', 'conversation.css');
  assert.match(mConvCss, /\.cv\.m\s+\.mcomp\s+\.mcomp-row1\s+\.in\s+textarea[\s\S]*?outline:\s*none/u, '手机输入框 textarea 须设置 outline: none');
  const plgCss = read('client', 'src', 'cv', 'plugins.css');
  let barePlgBtn = [];
  postcss.parse(plgCss).walkRules((r) => {
    for (const raw of r.selectors) {
      const sel = raw.replace(/\s+/gu, ' ').trim();
      if (/^\.cv\s+\.btn\.(?:danger|ghost)$/u.test(sel)) barePlgBtn.push(sel);
    }
  });
  assert.deepEqual(barePlgBtn, [], 'plugins.css 不得无作用域覆写全站 .cv .btn.danger / .cv .btn.ghost');
});
