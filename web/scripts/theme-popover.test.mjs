import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  computeThemePopLayout,
  THEME_POP_GAP,
  THEME_POP_MARGIN,
  THEME_POP_WIDTH,
} from '../client/src/cv/palettes.ts';

test('桌面常规与窄侧栏：弹窗沿按钮左对齐并在按钮上方弹出，不越出视口', () => {
  const desktop = computeThemePopLayout(
    { left: 84, right: 147, top: 765.5, bottom: 793.5 },
    { width: 1280, height: 800 },
  );
  assert.equal(desktop.left, 84);
  assert.equal(desktop.width, THEME_POP_WIDTH);
  assert.equal(desktop.bottom, Math.round(800 - 765.5 + THEME_POP_GAP));
  assert.equal(desktop.top, undefined);
  assert.ok(desktop.left + desktop.width <= 1280 - THEME_POP_MARGIN);

  // 窄侧栏 196px：按钮靠左，浮层不受侧栏宽度截断，在视口内完整展示
  const narrow = computeThemePopLayout(
    { left: 68, right: 131, top: 765.5, bottom: 793.5 },
    { width: 1280, height: 800 },
  );
  assert.equal(narrow.left, 68);
  assert.equal(narrow.width, THEME_POP_WIDTH);
  assert.ok(narrow.left >= THEME_POP_MARGIN);
  assert.ok(narrow.left + narrow.width <= 1280 - THEME_POP_MARGIN);
});

test('移动端常规与极窄视口：右边界防溢出向左夹紧，始终保持在安全边距内', () => {
  const mobile390 = computeThemePopLayout(
    { left: 84, right: 149, top: 804.5, bottom: 832.5 },
    { width: 390, height: 844 },
  );
  assert.equal(mobile390.left, 84);
  assert.equal(mobile390.width, THEME_POP_WIDTH);
  assert.ok(mobile390.left + mobile390.width <= 390 - THEME_POP_MARGIN);

  // 极窄 320px 视口：84 + 248 = 332 > 310，应自动向左夹紧至 62
  const mobile320 = computeThemePopLayout(
    { left: 84, right: 149, top: 530, bottom: 558 },
    { width: 320, height: 568 },
  );
  assert.equal(mobile320.width, THEME_POP_WIDTH);
  assert.equal(mobile320.left, 320 - THEME_POP_MARGIN - THEME_POP_WIDTH);
  assert.ok(mobile320.left >= THEME_POP_MARGIN);
  assert.ok(mobile320.left + mobile320.width <= 320 - THEME_POP_MARGIN);

  // 超窄 240px 视口：弹窗宽度自动收缩到 viewport.width - 2 * margin
  const tiny = computeThemePopLayout(
    { left: 60, right: 120, top: 500, bottom: 528 },
    { width: 240, height: 568 },
  );
  assert.equal(tiny.width, 220);
  assert.equal(tiny.left, THEME_POP_MARGIN);
});

test('按钮靠近顶部上方空间不足时，自动向下翻转并限制最大高度', () => {
  const nearTop = computeThemePopLayout(
    { left: 80, right: 140, top: 40, bottom: 68 },
    { width: 1280, height: 800 },
  );
  assert.equal(nearTop.bottom, undefined);
  assert.equal(nearTop.top, 68 + THEME_POP_GAP);
  assert.equal(nearTop.maxHeight, 800 - 68 - THEME_POP_GAP - THEME_POP_MARGIN);
});
