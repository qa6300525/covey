// 点击热区扩展（::before / ::after）静态防回退守卫：
// 1. base-shell.css 底部定位基准清单（:where(...) { position: relative }）必须与 ::after 热区清单完全对齐；
// 2. 定位基准须落在 @layer base，确保零权重且低于 @layer legacy，绝不覆盖 .ws-grip 等显式 position: absolute/fixed/sticky；
// 3. @media (pointer: coarse) 下侧栏 .a-tacts/.a-gacts 内相邻 24px 按钮（.a-pinb、.a-editb）不得撑到 44px 互盖；
// 4. 全站 client/src/**/*.css 所有 ::before/::after 点击热区扩展规则的宿主均须具备非 static 定位基准。
// 跑：npm run test:hit-area
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { specificity, cmp } from './css-specificity.mjs';

const require = createRequire(import.meta.url);
const { LEGACY, wrapLegacy } = require('./wrap-legacy-layer.cjs');
const { NAMES: LAYER_ORDER } = require('./layer-order.cjs');

const LEGACY_FILES = new Set(LEGACY);
const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '..', 'client', 'src');
const BASE_SHELL = path.join(SRC, 'cv', 'base-shell.css');

function walkCss(dir) {
  const out = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...walkCss(full));
    else if (entry.name.endsWith('.css')) out.push(full);
  }
  return out.sort();
}

function parseStylesheet(fullPath) {
  const rel = path.relative(SRC, fullPath).split(path.sep).join('/');
  const root = postcss.parse(fs.readFileSync(fullPath, 'utf8'), { from: rel });
  if (LEGACY_FILES.has(rel)) wrapLegacy(root, postcss.AtRule, rel);
  return { rel, root };
}

function ancestors(node) {
  const out = [];
  for (let p = node.parent; p && p.type !== 'root'; p = p.parent) out.push(p);
  return out;
}

function layerOf(node) {
  const at = ancestors(node).find((p) => p.type === 'atrule' && p.name === 'layer');
  return at ? at.params.trim() : '';
}

function mediaOf(node) {
  return ancestors(node)
    .filter((p) => p.type === 'atrule' && p.name === 'media')
    .map((p) => p.params.replace(/\s+/gu, ' ').trim());
}

function declsOf(rule) {
  const out = {};
  rule.each((n) => {
    if (n.type === 'decl') out[n.prop.toLowerCase()] = n.value.replace(/\s+/gu, ' ').trim();
  });
  return out;
}

function splitTopLevel(str) {
  const out = [];
  let depth = 0;
  let cur = '';
  for (const ch of str) {
    if (ch === '(' || ch === '[') depth += 1;
    else if (ch === ')' || ch === ']') depth = Math.max(0, depth - 1);
    if (ch === ',' && depth === 0) {
      if (cur.trim()) out.push(cur.replace(/\s+/gu, ' ').trim());
      cur = '';
    } else {
      cur += ch;
    }
  }
  if (cur.trim()) out.push(cur.replace(/\s+/gu, ' ').trim());
  return out;
}

/** 展开单个选择器里的顶层 :is(...) / :where(...)，用于静态比对宿主与定位规则 */
function expandSelector(sel) {
  const clean = sel.replace(/\s+/gu, ' ').trim();
  const match = /:(?:is|where)\(([^()]*)\)/u.exec(clean);
  if (!match) return [clean];
  const prefix = clean.slice(0, match.index);
  const suffix = clean.slice(match.index + match[0].length);
  const parts = splitTopLevel(match[1]);
  return parts.flatMap((part) => expandSelector(`${prefix}${part}${suffix}`));
}

function findDuplicates(list) {
  const seen = new Set();
  const dups = new Set();
  for (const item of list) {
    if (seen.has(item)) dups.add(item);
    seen.add(item);
  }
  return [...dups];
}

function loadBaseShellHitRules() {
  const { root } = parseStylesheet(BASE_SHELL);
  let anchorRule = null;
  let desktopAfterRule = null;
  let coarseAfterRule = null;
  const coarseCaps = [];

  root.walkRules((rule) => {
    const sel = rule.selector.replace(/\s+/gu, ' ').trim();
    const decls = declsOf(rule);
    const media = mediaOf(rule);
    const isCoarse = media.some((m) => /\(pointer\s*:\s*coarse\)/u.test(m));

    if (!isCoarse && /^:where\(\.cv\)\s*:where\([\s\S]+\)$/u.test(sel) && decls.position === 'relative') {
      anchorRule = rule;
    }
    if (!isCoarse && /^\.cv\s*:is\([\s\S]+\)::after$/u.test(sel) && decls.position === 'absolute' && /max\(100%,\s*24px\)/u.test(decls.width || '')) {
      desktopAfterRule = rule;
    }
    if (isCoarse && /^\.cv\s*:is\([\s\S]+\)::after$/u.test(sel) && /var\(--hit\)/u.test(decls.width || '')) {
      coarseAfterRule = rule;
    }
    if (isCoarse && /::after\b/u.test(sel) && /\.(?:a-pinb|wt-x)\b/u.test(sel) && !/var\(--hit\)/u.test(decls.width || '')) {
      coarseCaps.push(rule);
    }
  });

  const parseList = (rule, pattern) => {
    const sel = rule.selector.replace(/\s+/gu, ' ').trim();
    const m = pattern.exec(sel);
    assert.ok(m, `无法从选择器解析热区清单：${sel.slice(0, 120)}`);
    return splitTopLevel(m[1]);
  };

  assert.ok(anchorRule, 'base-shell.css 缺少热区定位基准规则 :where(.cv) :where(...) { position: relative }');
  assert.ok(desktopAfterRule, 'base-shell.css 缺少桌面端热区规则 .cv :is(...)::after');
  assert.ok(coarseAfterRule, 'base-shell.css 缺少粗指针热区规则 @media (pointer: coarse) .cv :is(...)::after');

  return {
    anchorRule,
    desktopAfterRule,
    coarseAfterRule,
    coarseCaps,
    anchorList: parseList(anchorRule, /^:where\(\.cv\)\s*:where\(([\s\S]+)\)$/u),
    desktopList: parseList(desktopAfterRule, /^\.cv\s*:is\(([\s\S]+)\)::after$/u),
    coarseList: parseList(coarseAfterRule, /^\.cv\s*:is\(([\s\S]+)\)::after$/u),
  };
}

/** 剥除前缀状态修饰与组合上下文，取目标元素末段（含 .a-pinb 或 .st-seg button 等） */
function stripRootPrefix(sel) {
  return sel
    .replace(/\s+/gu, ' ')
    .trim()
    .replace(/^\.cv(?:\.m|:not\(\.m\))?\s+/u, '');
}

/** 粗略匹配：hostSel 是否被 posSel 覆盖（精确相等、去 .cv 前缀相等，或目标叶选择器后缀匹配） */
function positionCovers(posSel, hostSel) {
  const p = stripRootPrefix(posSel);
  const h = stripRootPrefix(hostSel);
  if (p === h) return true;
  if (h.endsWith(` ${p}`)) return true;
  // 如 .cv .plg-more-btn 覆盖 .cv.m .plg-more-btn
  const pNoM = posSel.replace(/\.cv\.m\b/u, '.cv').replace(/\s+/gu, ' ').trim();
  const hNoM = hostSel.replace(/\.cv\.m\b/u, '.cv').replace(/\s+/gu, ' ').trim();
  if (pNoM === hNoM) return true;
  return false;
}

test('base-shell.css 定位基准清单与 ::after 热区清单严格一致，零漏配、零重复', () => {
  const { anchorList, desktopList, coarseList } = loadBaseShellHitRules();

  assert.deepEqual(findDuplicates(anchorList), [], '定位基准清单存在重复选择器');
  assert.deepEqual(findDuplicates(desktopList), [], '桌面端 ::after 热区清单存在重复选择器');
  assert.deepEqual(findDuplicates(coarseList), [], '粗指针 ::after 热区清单存在重复选择器');

  const anchorSet = new Set(anchorList);
  const desktopSet = new Set(desktopList);
  const coarseSet = new Set(coarseList);

  const missingInAnchor = desktopList.filter((s) => !anchorSet.has(s));
  const extraInAnchor = anchorList.filter((s) => !desktopSet.has(s));
  const missingInCoarseAnchor = coarseList.filter((s) => !anchorSet.has(s));
  const extraInCoarse = coarseList.filter((s) => !desktopSet.has(s));

  assert.deepEqual(
    missingInAnchor,
    [],
    `base-shell.css 定位基准 :where(...) 清单漏掉了以下 ::after 热区选择器（会导致伪元素相对外层定位并遮挡相邻按钮）：${missingInAnchor.join(', ')}`,
  );
  assert.deepEqual(extraInAnchor, [], `定位基准清单多出了未出现在 ::after 里的选择器：${extraInAnchor.join(', ')}`);
  assert.deepEqual(missingInCoarseAnchor, [], `粗指针 ::after 清单存在未配置定位基准的选择器：${missingInCoarseAnchor.join(', ')}`);
  assert.deepEqual(extraInCoarse, [], `粗指针 ::after 清单多出了未出现在桌面 ::after 里的选择器：${extraInCoarse.join(', ')}`);

  for (const required of ['.a-pinb', '.a-editb', '.ws-grip']) {
    assert.ok(anchorSet.has(required), `定位基准清单须包含 ${required}`);
  }
});

test('base-shell.css 定位基准规则位于 @layer base，不会压过 legacy 等层里显式的 position: absolute/fixed/sticky', () => {
  const { anchorRule, anchorList } = loadBaseShellHitRules();
  const anchorLayer = layerOf(anchorRule);
  assert.equal(
    anchorLayer,
    'base',
    `热区定位基准 :where(.cv) :where(...) 须放在 @layer base（当前在 @layer ${anchorLayer || '未进层'}），否则在级联层上会压过 @layer legacy 里的 position: absolute（如 workspace.css 的 .ws-grip）`,
  );

  const anchorLayerIdx = LAYER_ORDER.indexOf(anchorLayer);
  assert.ok(anchorLayerIdx >= 0, `未知层名：${anchorLayer}`);

  const nonRelativeHits = [];
  for (const full of walkCss(SRC)) {
    const { rel, root } = parseStylesheet(full);
    if (rel === 'cv/base-shell.css') continue;
    root.walkRules((rule) => {
      const decls = declsOf(rule);
      if (!decls.position || !/^(?:absolute|fixed|sticky)$/u.test(decls.position)) return;
      const layer = layerOf(rule);
      const layerIdx = layer ? LAYER_ORDER.indexOf(layer) : LAYER_ORDER.length;
      for (const rawSel of splitTopLevel(rule.selector)) {
        if (/::(?:before|after)\b/u.test(rawSel)) continue;
        for (const expanded of expandSelector(rawSel)) {
          for (const item of anchorList) {
            if (positionCovers(item, expanded) && stripRootPrefix(expanded) === item) {
              nonRelativeHits.push({ rel, sel: expanded, pos: decls.position, layer, layerIdx, item });
            }
          }
        }
      }
    });
  }

  assert.ok(
    nonRelativeHits.some((h) => h.item === '.ws-grip' && h.pos === 'absolute'),
    '应能扫到 workspace.css 中 .ws-grip 的 position: absolute，防止校验空转',
  );

  for (const hit of nonRelativeHits) {
    assert.ok(
      anchorLayerIdx < hit.layerIdx,
      `base-shell.css 的热区定位基准（@layer ${anchorLayer}）不得等于或高于 ${hit.rel} 中 ${hit.sel} { position: ${hit.pos} }（@layer ${hit.layer}）`,
    );
  }
});

test('@media (pointer: coarse) 下侧栏 .a-tacts/.a-gacts 内相邻 24px 按钮（.a-pinb、.a-editb）热区不扩到 44px 互盖', () => {
  const { coarseAfterRule, coarseCaps } = loadBaseShellHitRules();
  assert.ok(
    coarseCaps.length > 0,
    '@media (pointer: coarse) 下须为侧栏 .a-tacts/.a-gacts 内的 .a-pinb、.a-editb 收口 ::after 尺寸，避免 44px 伪元素盖住相邻的 24px 按钮',
  );

  const genericSpec = specificity(coarseAfterRule.selector);
  const coveredTargets = new Set();

  for (const capRule of coarseCaps) {
    const decls = declsOf(capRule);
    assert.match(decls.width || '', /^(?:100%|max\(100%,\s*24px\))$/u, `粗指针侧栏按钮收口宽度应为 100% 或 max(100%, 24px)，当前：${decls.width}`);
    assert.match(decls.height || '', /^(?:100%|max\(100%,\s*24px\))$/u, `粗指针侧栏按钮收口高度应为 100% 或 max(100%, 24px)，当前：${decls.height}`);

    for (const rawSel of splitTopLevel(capRule.selector)) {
      const capSpec = specificity(rawSel);
      assert.ok(
        cmp(capSpec, genericSpec) >= 0,
        `收口规则 ${rawSel} 权重 [${capSpec}] 低于通用粗指针规则 [${genericSpec}]，会被反压`,
      );
      for (const expanded of expandSelector(rawSel)) {
        if (/\.a-tacts\b/u.test(expanded) && /\.a-pinb::after\b/u.test(expanded)) coveredTargets.add('tacts-pinb');
        if (/\.a-tacts\b/u.test(expanded) && /\.a-editb::after\b/u.test(expanded)) coveredTargets.add('tacts-editb');
        if (/\.a-gacts\b/u.test(expanded) && /\.a-pinb::after\b/u.test(expanded)) coveredTargets.add('gacts-pinb');
        if (/\.a-gacts\b/u.test(expanded) && /\.a-editb::after\b/u.test(expanded)) coveredTargets.add('gacts-editb');
        if (/\.wt-tab\b/u.test(expanded) && /\.wt-x::after\b/u.test(expanded)) coveredTargets.add('wt-tab-wtx');
      }
    }
  }

  for (const key of ['tacts-pinb', 'tacts-editb', 'gacts-pinb', 'gacts-editb', 'wt-tab-wtx']) {
    assert.ok(coveredTargets.has(key), `粗指针密集按钮收口规则未覆盖 ${key}`);
  }
});

test('全站 client/src/**/*.css 所有 ::before/::after 点击热区扩展规则均配有定位基准', () => {
  const positionHosts = [];
  const hitPseudoHosts = [];
  const seenFiles = new Set();

  for (const full of walkCss(SRC)) {
    const { rel, root } = parseStylesheet(full);
    root.walkRules((rule) => {
      const decls = declsOf(rule);
      const rawSels = splitTopLevel(rule.selector);

      // 收集所有带非 static 定位的宿主选择器
      if (decls.position && /^(?:relative|absolute|fixed|sticky)$/u.test(decls.position)) {
        for (const rawSel of rawSels) {
          if (/::(?:before|after)\b/u.test(rawSel)) continue;
          for (const expanded of expandSelector(rawSel)) {
            positionHosts.push(expanded);
          }
        }
      }

      // 识别点击热区扩展伪元素规则（position: absolute，无 pointer-events: none、无 content: none，
      // 且带 --hit / max(100% / 负 inset 扩展）
      const isHitExpansion =
        decls.position === 'absolute'
        && decls['pointer-events'] !== 'none'
        && decls.content !== 'none'
        && (
          /var\(--hit\)|max\(100%/u.test(`${decls.width || ''} ${decls.height || ''}`)
          || /(?:^|\s)-\d+px\b/u.test(decls.inset || '')
        );

      if (!isHitExpansion) return;
      for (const rawSel of rawSels) {
        if (!/::(?:before|after)\b/u.test(rawSel)) continue;
        seenFiles.add(rel);
        const hostRaw = rawSel.replace(/::(?:before|after)\b/gu, '').trim();
        for (const host of expandSelector(hostRaw)) {
          hitPseudoHosts.push({ rel, host });
        }
      }
    });
  }

  // 确认扫描覆盖到了已知五处热区规则文件，防空转
  for (const expected of ['cv/base-shell.css', 'components/ui/ui.css', 'cv/m/primitives.css', 'cv/plugins.css', 'cv/room-split.css']) {
    assert.ok(seenFiles.has(expected), `全站热区扫描未覆盖 ${expected}`);
  }

  const missing = [];
  for (const { rel, host } of hitPseudoHosts) {
    const ok = positionHosts.some((posSel) => positionCovers(posSel, host));
    if (!ok) missing.push(`${rel}: ${host}`);
  }

  assert.deepEqual(
    missing,
    [],
    `以下点击热区扩展伪元素宿主缺少 position: relative/absolute/fixed/sticky 定位基准：\n- ${missing.join('\n- ')}`,
  );
});
