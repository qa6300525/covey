// 列表里的东西挪位置时滑过去（T1002，cv/flip.ts 的 moves）：哪些要滑、滑多少，哪些淡入，哪些不动。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { moves } from '../client/src/cv/flip.ts';

const a = { n: 'a' };
const b = { n: 'b' };
const c = { n: 'c' };

test('上面插进来一件：下面的从原位置滑下去，新的淡入', () => {
  const before = new Map([[a, 0], [b, 60]]);
  const after = new Map([[c, 0], [a, 60], [b, 120]]);
  assert.deepEqual(moves(before, after, 1000), [{ el: c, dy: null }, { el: a, dy: -60 }, { el: b, dy: -60 }]);
});

test('没挪、只挪了 1px（字宽抖动）的不动', () => {
  assert.deepEqual(moves(new Map([[a, 10], [b, 50]]), new Map([[a, 10], [b, 51]]), 1000), []);
});

test('一下挪得比一屏半还远的不滑（是整页换了，不是挪了一截）', () => {
  assert.deepEqual(moves(new Map([[a, 0]]), new Map([[a, 2000]]), 1200), []);
});

test('往上挪（上面那件做完拿掉了）也滑', () => {
  assert.deepEqual(moves(new Map([[a, 0], [b, 60]]), new Map([[b, 0]]), 1000), [{ el: b, dy: 60 }]);
});

test('只有增删、换序才量了比（T1081）：同一批元素同样顺序（只改了字）不起动画', async () => {
  const { sameOrder } = await import('../client/src/cv/flip.ts');
  assert.equal(sameOrder([a, b], [a, b]), true);
  assert.equal(sameOrder([a, b], [b, a]), false);
  assert.equal(sameOrder([a, b], [a, b, c]), false);
  assert.equal(sameOrder([], []), true);
});

test('一下冒出太多、刚挂上、冷启静默期都不动画（T1081 二期：侧栏展开一次起 80 多个 WAAPI 动画，INP 592 毫秒）', async () => {
  const { flipAnimates, FLIP_MAX_ADDED } = await import('../client/src/cv/flip.ts');
  assert.equal(FLIP_MAX_ADDED, 8);
  assert.equal(flipAnimates(10, 1, false), true, '平常一两件增删照旧滑');
  assert.equal(flipAnimates(0, 1, false), false, '上一次没有东西（刚展开、刚挂上）');
  assert.equal(flipAnimates(10, 9, false), false, '一下冒出 9 个（展开侧栏、展开“其余 N 个”）');
  assert.equal(flipAnimates(10, 1, true), false, '冷启静默期');
});

test('冷启静默期（T1089 补）：线上快照到了再等 600 毫秒；离线冷启（一直没到）挂上后满 3 秒照样放开；两样都不超过 3 秒', async () => {
  const { bootQuietLeft, BOOT_QUIET_MS, BOOT_QUIET_MAX_MS } = await import('../client/src/lib/bootQuiet.ts');
  assert.equal(BOOT_QUIET_MS, 600);
  assert.equal(BOOT_QUIET_MAX_MS, 3000);
  assert.equal(bootQuietLeft(false, 1000, 1000), 3000, '刚挂上、还没取到：最多等 3 秒');
  assert.equal(bootQuietLeft(false, 1000, 3500), 500);
  assert.equal(bootQuietLeft(false, 1000, 9000), 0, '早过了 3 秒');
  assert.equal(bootQuietLeft(true, 1000, 1200), 600, '取到了：再等 600 毫秒');
  assert.equal(bootQuietLeft(true, 1000, 3700), 300, '取到时已快满 3 秒：不超过 3 秒');
});

test('useFlip 去掉 characterData 监听且仅测量视口内元素，不击穿 content-visibility: auto', async () => {
  const { readFileSync } = await import('node:fs');
  const flipMod = await import('../client/src/cv/flip.ts');
  const src = readFileSync(new URL('../client/src/cv/flip.ts', import.meta.url), 'utf8');

  assert.doesNotMatch(src, /characterData\s*:\s*true/u, 'useFlip 的 MutationObserver 不得监听 characterData');
  assert.equal(typeof flipMod.collectVisibleOffsets, 'function', 'flip.ts 须导出视口内测量纯函数 collectVisibleOffsets');

  const measured = [];
  const mkEl = (id, top, height = 30) => ({
    id,
    getBoundingClientRect() {
      measured.push(id);
      return { top, bottom: top + height, height };
    },
  });
  const box = {
    scrollTop: 100,
    clientHeight: 300,
    getBoundingClientRect: () => ({ top: 100, bottom: 400, height: 300 }),
  };
  const eAbove = mkEl('above', -40);
  const eIn1 = mkEl('in1', 120);
  const eIn2 = mkEl('in2', 360);
  const eBelow1 = mkEl('below1', 520);
  const eBelow2 = mkEl('below2', 900);
  const all = [eAbove, eIn1, eIn2, eBelow1, eBelow2];

  // 1. 有 IntersectionObserver 维护的 visibleSet 时：完全不调用视口外元素的 getBoundingClientRect
  measured.length = 0;
  const withVis = flipMod.collectVisibleOffsets(box, all, {
    visible: new Set([eIn1, eIn2]),
    viewportHeight: 900,
  });
  assert.deepEqual(measured, ['in1', 'in2'], '已由 visibleSet 过滤时绝不测量视口外元素');
  assert.deepEqual([...withVis.keys()], [eIn1, eIn2]);
  assert.equal(withVis.get(eIn1), 120);
  assert.equal(withVis.get(eIn2), 360);

  // 2. 无 visibleSet 兜底路径：仅收录视口内条目并在跌出视口底部后提前中止扫描
  measured.length = 0;
  const fallback = flipMod.collectVisibleOffsets(box, all, { viewportHeight: 900, margin: 0 });
  assert.deepEqual([...fallback.keys()], [eIn1, eIn2], '兜底路径只收录视口内元素');
  assert.equal(measured.includes('below2'), false, '越过视口底部后应提前终止后续元素测量');
});
