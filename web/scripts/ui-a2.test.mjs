// W50 UI-A2 单测：去卡顿动效（dotpulse opacity / spin-l / theme-switching）、字体 CLS 防护与 Covey Quote、
// 6 主题根底色防白闪、WCAG AA 对比度全覆盖、统一 --z-* 层级（含 T287 QuotaOrb z:65）与 .feed-dock、T292 降权保护。
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/ui-a2.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import * as LIB from '../client/src/cv/lib.ts';
import * as PALETTES_MOD from '../client/src/cv/palettes.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readClient = (rel) => readFileSync(join(ROOT, 'client', rel), 'utf8');
const readCv = (name) => readFileSync(join(ROOT, 'client', 'src', 'cv', name), 'utf8');

function loadStoreModule() {
  const src = readCv('store.ts');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id === 'react') {
      return { useSyncExternalStore: (_sub, snap) => snap() };
    }
    if (id === './lib') return LIB;
    if (id === './palettes') return PALETTES_MOD;
    throw new Error(`Unexpected require in store.ts: ${id}`);
  };
  new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
  return mod.exports;
}

function hexToRgb(hex) {
  let h = hex.trim().replace(/^#/u, '');
  if (h.length === 3) h = h.split('').map((c) => c + c).join('');
  const n = Number.parseInt(h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function relLum(hex) {
  const [r, g, b] = hexToRgb(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(a, b) {
  const la = relLum(a);
  const lb = relLum(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

function extractVars(block) {
  const out = {};
  for (const m of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;}\n]+)/giu)) {
    out[m[1]] = m[2].trim();
  }
  return out;
}

function findBlock(css, selectorRe) {
  const m = css.match(new RegExp(`${selectorRe.source}\\s*\\{([^}]*)\\}`, 'u'));
  return m ? m[1] : '';
}

function findKeyframes(css, name) {
  const m = new RegExp(`@keyframes\\s+${name}\\s*\\{`, 'u').exec(css);
  if (!m) return '';
  let depth = 1;
  let i = m.index + m[0].length;
  const start = i;
  while (i < css.length && depth > 0) {
    if (css[i] === '{') depth += 1;
    else if (css[i] === '}') depth -= 1;
    i += 1;
  }
  return css.slice(start, i - 1);
}

test('covey.css：dotpulse 改为纯 opacity 合成动画，spin-l 走 GPU transform，新增 .theme-switching 禁用过渡', () => {
  const css = readCv('covey.css');

  const dotpulse = findKeyframes(css, 'dotpulse');
  assert.ok(dotpulse, '缺少 @keyframes dotpulse');
  assert.match(dotpulse, /opacity/u, 'dotpulse 必须使用 opacity');
  assert.doesNotMatch(dotpulse, /box-shadow/u, 'dotpulse 禁止再使用会触发每帧重绘的 box-shadow');

  const spinL = findKeyframes(css, 'spin-l');
  assert.ok(spinL, '缺少 @keyframes spin-l');
  assert.match(spinL, /transform\s*:\s*rotate\(36000deg\)/u, 'spin-l 必须使用 36000deg 长周期 transform');

  assert.match(css, /\.cv\s+\.dot\.tone-running[^{]*\{[^}]*animation\s*:\s*spin-l\s+120s\s+linear\s+infinite/u, '运行态旋转环应使用 spin-l');
  assert.match(css, /\.cv\s+svg\.spin\s*\{[^}]*animation\s*:\s*spin-l\s+120s\s+linear\s+infinite/u, 'svg.spin 应使用 spin-l');
  assert.match(css, /\.cv\s+\.nowrow>svg\.sp\s*\{[^}]*animation\s*:\s*spin-l\s+120s\s+linear\s+infinite/u, 'nowrow 旋转图标应使用 spin-l');
  assert.match(css, /@keyframes\s+spin\s*\{/u, '保留 @keyframes spin 兼容其它样式表');

  assert.match(
    css,
    /html\.theme-switching[\s\S]*?html\.theme-switching\s+\*[\s\S]*?\{[^}]*transition\s*:\s*none\s*!important/u,
    '缺少 html.theme-switching 切主题停过渡规则',
  );
});

test('字体防抖 CLS 与中文引号：font-display:optional、index.html preload、unify.css Covey Quote', () => {
  const coveyCss = readCv('covey.css');
  const unifyCss = readCv('unify.css');
  const html = readClient('index.html');

  const fontFaces = [...coveyCss.matchAll(/@font-face\s*\{[^}]*\}/gu)].map((m) => m[0]);
  assert.ok(fontFaces.length >= 2, 'covey.css 应保留 Inter 与 JetBrains Mono @font-face');
  for (const ff of fontFaces) {
    assert.match(ff, /font-display\s*:\s*optional/u, '字体必须使用 font-display: optional 消除 CLS');
    assert.doesNotMatch(ff, /font-display\s*:\s*swap/u, '不得再使用 font-display: swap');
  }

  assert.match(
    html,
    /<link\s+rel="preload"\s+href="\/client\/src\/cv\/fonts\/inter-latin-wght-normal\.woff2"\s+as="font"\s+type="font\/woff2"\s+crossorigin>/u,
    'index.html 需预加载 Inter woff2 字体',
  );
  assert.match(html, /<link\s+rel="manifest"\s+href="\{\{publicBase\}\}\/manifest\.webmanifest"\s+crossorigin="use-credentials">/u, '必须保留 manifest 链接');
  assert.match(html, /<title>Covey · 我的 AI 团队<\/title>/u, '必须保留默认标题');

  const quoteFace = findBlock(unifyCss, /@font-face(?=\s*\{[^}]*"Covey Quote")/);
  assert.ok(quoteFace, 'unify.css 缺少 "Covey Quote" @font-face');
  assert.match(quoteFace, /unicode-range\s*:\s*U\+2018-2019\s*,\s*U\+201C-201D/iu, 'Covey Quote 必须限定中文引号码位');
  assert.match(unifyCss, /html\s+\.cv\s*\{[^}]*--font\s*:\s*"Covey Quote"/u, 'html .cv --font 需将 "Covey Quote" 置于首位并压过 craft.css');
});

test('统一 --z-* 层级刻度（固定 --z-orb: 65）与 .feed-dock 垂直排布容器，T287 QuotaOrb 不回退', () => {
  const coveyCss = readCv('covey.css');
  const orbCss = readCv('quota-orb.css');
  const unifyCss = readCv('unify.css');

  const zBlock = findBlock(coveyCss, /:root\s*,\s*\.cv(?=\s*\{[^}]*--z-orb)/);
  assert.ok(zBlock, 'covey.css 缺少统一 --z-* 定义块');
  const zVars = extractVars(zBlock);
  const expectedOrder = [
    '--z-content',
    '--z-sticky',
    '--z-float',
    '--z-tabbar',
    '--z-mask',
    '--z-sheet',
    '--z-modal',
    '--z-orb',
    '--z-popover',
    '--z-viewer',
    '--z-command',
    '--z-annotator',
    '--z-tooltip',
    '--z-toast',
  ];
  let prev = -Infinity;
  for (const name of expectedOrder) {
    assert.ok(name in zVars, `缺少层级变量 ${name}`);
    const val = Number(zVars[name]);
    assert.ok(Number.isFinite(val), `${name} 应为数字，实得 ${zVars[name]}`);
    assert.ok(val > prev, `${name}=${val} 必须严格大于前一级 ${prev}`);
    prev = val;
  }
  assert.equal(Number(zVars['--z-orb']), 65, 'T287 额度浮标 --z-orb 必须固定为 65');

  assert.match(orbCss, /\.cv\s+\.qo-anchor\s*\{[^}]*z-index\s*:\s*var\(--z-orb\s*,\s*65\)/u, 'qo-anchor 须绑定 var(--z-orb, 65)');
  assert.match(orbCss, /\.cv\.kb-open\s+\.qo-anchor\s*\{[^}]*display\s*:\s*none/u, 'T287 键盘弹出隐藏浮标规则不可丢失');
  assert.match(orbCss, /\.cv\s+\.qo-pop-wrap\s*\{[^}]*z-index\s*:\s*calc\(var\(--z-orb\s*,\s*65\)\s*\+\s*1\)/u, 'qo-pop-wrap 须紧贴 --z-orb 之上');
  assert.match(orbCss, /\.cv\s+\.qo-spin\s*\{[^}]*animation\s*:\s*spin-l/u, 'qo-spin 应复用 GPU spin-l');

  assert.match(coveyCss, /\.cv\s+\.feed-dock\s*\{[^}]*position\s*:\s*absolute[^}]*z-index\s*:\s*var\(--z-float\s*,\s*25\)[^}]*flex-direction\s*:\s*column[^}]*pointer-events\s*:\s*none/u, 'covey.css 需定义 .feed-dock 垂直悬浮容器');
  assert.match(coveyCss, /\.cv\s+\.feed-dock>\.to-latest\s*\{[^}]*position\s*:\s*relative[^}]*pointer-events\s*:\s*auto/u, '.feed-dock 内 .to-latest 需恢复相对定位与可点击');
  assert.match(coveyCss, /\.cv\.m\.kb-open\s+\.feed-dock\s*\{[^}]*display\s*:\s*none/u, '手机键盘打开时需隐藏 .feed-dock');
  assert.match(unifyCss, /\.cv\s+\.stale-bar\s*\{[^}]*z-index\s*:\s*calc\(var\(--z-sticky\s*,\s*10\)\s*\+\s*1\)/u, 'stale-bar 须接入 --z-sticky 层级');
});

test('T292 表格行内代码保护：covey.css 降低 .mdans code 权重，确保 table.css 规则始终胜出', () => {
  const coveyCss = readCv('covey.css');
  const tableCss = readCv('table.css');

  assert.doesNotMatch(coveyCss, /\.cv\s+\.mdans\s+code\s*\{/u, 'covey.css 不得保留高权重 .cv .mdans code{ 压制 table.css');
  assert.match(coveyCss, /:where\(\.cv\s+\.mdans\)\s+code\s*\{/u, 'covey.css 须用 :where(.cv .mdans) 降低行内代码权重');
  assert.match(coveyCss, /:where\(\.cv\s+\.mdans\)\s+pre\s+code\s*\{/u, 'covey.css 须用 :where(.cv .mdans) pre code 降低代码块权重');
  assert.match(
    tableCss,
    /\.cv\s+\.mdt\s+:is\(td,th\)\s+code,\.cv\s+\.mdt-body\s+:is\(td,th\)\s+code\{[^}]*display:inline-block[^}]*overflow-wrap:anywhere/u,
    'table.css 的 T292 规则必须完好无损',
  );
});

test('WCAG AA 对比度校准：unify.css 覆盖 6 套主题的辅助字与状态色，全部表面对比度 >= 4.5:1', () => {
  const themesCss = readCv('themes.css');
  const unifyCss = readCv('unify.css');

  const palettes = [
    { key: 'mist', light: true },
    { key: 'paper', light: true },
    { key: 'sage', light: true },
    { key: 'rose', light: true },
    { key: 'obsidian', light: false },
    { key: 'nord', light: false },
  ];

  const lightStatus = extractVars(findBlock(unifyCss, /html\s+\.cv\.light/));
  const darkStatus = extractVars(findBlock(unifyCss, /html\s+\.cv:not\(\.light\)/));
  assert.ok(lightStatus['--wait'] && lightStatus['--run'] && lightStatus['--done'] && lightStatus['--fail'] && lightStatus['--stop'], 'unify.css 缺少浅色状态色 AA 覆盖');
  assert.ok(darkStatus['--wait'] && darkStatus['--run'] && darkStatus['--done'] && darkStatus['--fail'] && darkStatus['--stop'], 'unify.css 缺少深色状态色 AA 覆盖');

  for (const { key, light } of palettes) {
    const baseVars = extractVars(findBlock(themesCss, new RegExp(`\\.cv\\.pal-${key}`)));
    const overrideVars = extractVars(findBlock(unifyCss, new RegExp(`html\\s+\\.cv\\.pal-${key}`)));
    assert.ok(overrideVars['--t3'], `unify.css 缺少 html .cv.pal-${key} 的 --t3 对比度覆盖`);

    const merged = { ...baseVars, ...(light ? lightStatus : darkStatus), ...overrideVars };
    for (const surf of ['--bg', '--s1', '--s2', '--side']) {
      const bg = merged[surf];
      assert.ok(bg && bg.startsWith('#'), `${key} 缺少 ${surf}`);
      for (const tok of ['--t1', '--t2', '--t3', '--accent-t', '--wait', '--run', '--done', '--fail', '--stop', '--hl-com']) {
        const fg = merged[tok];
        assert.ok(fg && fg.startsWith('#'), `${key} 缺少 ${tok}`);
        const ratio = contrastRatio(fg, bg);
        assert.ok(ratio >= 4.5, `${key} ${tok}(${fg}) on ${surf}(${bg}) 对比度 ${ratio.toFixed(2)} < 4.5`);
      }
    }
  }

  // 手机底栏待答数字角标对比度：深色琥珀底配深墨字，浅色深琥珀底配纯白字
  assert.match(unifyCss, /html\s+\.cv\.light\s+\.nb-tabs\s+em\s*\{[^}]*color\s*:\s*#fff/iu, '浅色底栏角标需用纯白字保 AA 对比度');
  assert.ok(contrastRatio('#ffffff', lightStatus['--wait']) >= 4.5, '浅色角标白字对比度不足');
  assert.ok(contrastRatio('#111111', darkStatus['--wait']) >= 8.0, '深色角标深墨字需 >= 8:1');
});

test('index.html 内联防白闪脚本与 store.ts 同步 6 套主题根底色与 .theme-switching 切主题流程', async () => {
  const html = readClient('index.html');
  for (const [key, bg] of [
    ['mist', '#f6f8fb'],
    ['paper', '#faf8f3'],
    ['sage', '#f4f8f5'],
    ['rose', '#faf6f8'],
    ['obsidian', '#0c0e13'],
    ['nord', '#101620'],
  ]) {
    assert.match(html, new RegExp(`${key}\\s*:\\s*['"]${bg}['"]`, 'i'), `index.html 首屏脚本缺少 ${key} 底色 ${bg}`);
  }
  assert.match(html, /covey\.palette/u, 'index.html 首屏脚本需读取 covey.palette');
  assert.match(html, /dataset\.theme/u, 'index.html 首屏脚本需写入 data-theme');
  assert.match(html, /dataset\.palette/u, 'index.html 首屏脚本需写入 data-palette');

  // 模拟浏览器 DOM 测试 store.ts 的 applyThemeChrome / switchTheme / setPalette
  const storage = new Map();
  const classes = new Set();
  const metaTheme = { name: 'theme-color', content: '#f6f8fb' };
  const metaApple = { name: 'apple-mobile-web-app-status-bar-style', content: 'default' };
  const rootEl = {
    dataset: {},
    style: {
      colorScheme: '',
      backgroundColor: '',
      props: {},
      setProperty(k, v) { this.props[k] = v; },
    },
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      toggle(c, force) { if (force) classes.add(c); else classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
  };
  const bodyEl = { style: { colorScheme: '', backgroundColor: '' } };
  const rafQueue = [];

  const prevWindow = globalThis.window;
  const prevDoc = globalThis.document;
  const prevRaf = globalThis.requestAnimationFrame;
  const prevGcs = globalThis.getComputedStyle;
  let reducedMotion = false;
  let computedStyleReads = 0;

  globalThis.window = {
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    matchMedia: () => ({ matches: reducedMotion }),
  };
  globalThis.document = {
    documentElement: rootEl,
    body: bodyEl,
    head: { appendChild: () => {} },
    querySelector: (sel) => {
      if (sel === 'meta[name="theme-color"]') return metaTheme;
      if (sel === 'meta[name="apple-mobile-web-app-status-bar-style"]') return metaApple;
      return null;
    },
    createElement: () => ({ name: '', content: '' }),
  };
  globalThis.requestAnimationFrame = (cb) => {
    rafQueue.push(cb);
    return rafQueue.length;
  };
  globalThis.getComputedStyle = () => {
    computedStyleReads += 1;
    return { backgroundColor: rootEl.style.backgroundColor, getPropertyValue: () => rootEl.style.backgroundColor };
  };

  try {
    const store = loadStoreModule();
    assert.equal(typeof store.applyThemeChrome, 'function', 'store.ts 需导出 applyThemeChrome');
    assert.equal(typeof store.switchTheme, 'function', 'store.ts 需导出 switchTheme');
    assert.equal(store.THEME_SWITCHING, 'theme-switching');

    // 启动初始化应写入默认 mist 根底色
    assert.equal(rootEl.dataset.palette, 'mist');
    assert.equal(rootEl.dataset.theme, 'light');
    assert.equal(rootEl.style.backgroundColor, '#f6f8fb');
    assert.equal(metaTheme.content, '#f6f8fb');

    // 切到 obsidian（深色）：切换期间挂上 theme-switching，双 rAF 后摘除
    let sawSwitchingInsideApply = false;
    store.setPalette('obsidian');
    assert.equal(classes.has('theme-switching'), true, 'setPalette 期间应挂上 theme-switching');
    assert.equal(rootEl.dataset.palette, 'obsidian');
    assert.equal(rootEl.dataset.theme, 'dark');
    assert.equal(rootEl.style.colorScheme, 'dark');
    assert.equal(rootEl.style.backgroundColor, '#0c0e13');
    assert.equal(bodyEl.style.backgroundColor, '#0c0e13');
    assert.equal(metaTheme.content, '#0c0e13');
    assert.equal(metaApple.content, 'black');
    assert.ok(computedStyleReads >= 1, '切主题需强制触发一次样式刷新');

    // 第 1 帧仍在，第 2 帧摘除
    assert.equal(rafQueue.length, 1);
    rafQueue.shift()();
    assert.equal(classes.has('theme-switching'), true, '首帧结束前仍保留 theme-switching');
    assert.equal(rafQueue.length, 1);
    rafQueue.shift()();
    assert.equal(classes.has('theme-switching'), false, '双 rAF 后应摘除 theme-switching');

    // 逐一切换全部 6 套主题核对根底色
    const expected = {
      mist: ['#f6f8fb', 'light', 'default'],
      paper: ['#faf8f3', 'light', 'default'],
      sage: ['#f4f8f5', 'light', 'default'],
      rose: ['#faf6f8', 'light', 'default'],
      obsidian: ['#0c0e13', 'dark', 'black'],
      nord: ['#101620', 'dark', 'black'],
    };
    for (const [k, [bg, scheme, bar]] of Object.entries(expected)) {
      store.setPalette(k);
      while (rafQueue.length) rafQueue.shift()();
      assert.equal(rootEl.dataset.palette, k);
      assert.equal(rootEl.dataset.theme, scheme);
      assert.equal(rootEl.style.backgroundColor, bg);
      assert.equal(metaTheme.content, bg);
      assert.equal(metaApple.content, bar);
    }

    // apply 抛错时仍需清理 theme-switching
    assert.throws(() => {
      store.switchTheme(() => {
        sawSwitchingInsideApply = classes.has('theme-switching');
        throw new Error('boom');
      });
    }, /boom/);
    assert.equal(sawSwitchingInsideApply, true);
    while (rafQueue.length) rafQueue.shift()();
    assert.equal(classes.has('theme-switching'), false, '抛错后双 rAF 仍须清理 theme-switching');

    // 减弱动效时直通，不挂 theme-switching
    reducedMotion = true;
    let called = false;
    store.switchTheme(() => {
      called = true;
      assert.equal(classes.has('theme-switching'), false);
    });
    assert.equal(called, true);
  } finally {
    if (prevWindow === undefined) delete globalThis.window; else globalThis.window = prevWindow;
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevRaf === undefined) delete globalThis.requestAnimationFrame; else globalThis.requestAnimationFrame = prevRaf;
    if (prevGcs === undefined) delete globalThis.getComputedStyle; else globalThis.getComputedStyle = prevGcs;
  }

  // ThemeLayer.tsx 需在挂载/切配色时同步根底色且保持 themeClass 契约
  const themeLayerSrc = readCv('ThemeLayer.tsx');
  assert.match(themeLayerSrc, /applyThemeChrome/u, 'ThemeLayer.tsx 需同步调用 applyThemeChrome');
  assert.match(themeLayerSrc, /`cv\$\{ui\.light \? ' light' : ''\} pal-\$\{ui\.palette\} bmode-\$\{ui\.badgeStyle\}`/u, 'themeClass 必须保留 6 主题与 3 种徽标类名');
});
