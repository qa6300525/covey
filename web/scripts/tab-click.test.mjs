// 顶部工作标签“有时点不了、过一会儿又能点”的几条原因各一组：
// 拖拽收尾丢了 pointerup、分屏时停在不进分屏的页面、划词浮条叠在标签栏上、Option 角标按下就收、轻菜单的透明全屏罩。
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { followPointer, pointerStep } from '../client/src/lib/pointerSession.ts';
import { createInitialPaneLayout, openBesidePure, paneFocusUrl } from '../client/src/cv/splitLayout.ts';
import { clampSelectionCoords } from '../client/src/cv/noteModel.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');
const readClient = (rel) => readFileSync(join(CV, '..', rel), 'utf8');

const ev = (type, init = {}) => Object.assign(new Event(type), init);

/** 用 Node 自带的 EventTarget 当 window 和 document，跑一次真实的监听挂载和撤销 */
function withFakeWindow(fn) {
  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  const win = new EventTarget();
  const doc = new EventTarget();
  doc.visibilityState = 'visible';
  globalThis.window = win;
  globalThis.document = doc;
  try {
    fn(win, doc);
  } finally {
    globalThis.window = prevWin;
    globalThis.document = prevDoc;
  }
}

test('pointerStep：主键已松开的移动、取消、失焦、又按一次都算收尾', () => {
  assert.equal(pointerStep({ type: 'pointermove', pointerId: 1, buttons: 1 }, 1), 'move');
  assert.equal(pointerStep({ type: 'pointermove', pointerId: 1, buttons: 0 }, 1), 'released', '松手发生在 iframe 上或窗口外：回来时的移动不带主键');
  assert.equal(pointerStep({ type: 'pointermove', pointerId: 2, buttons: 1 }, 1), 'ignore', '别的指针不管');
  assert.equal(pointerStep({ type: 'pointerup', pointerId: 1 }, 1), 'up');
  assert.equal(pointerStep({ type: 'pointerup', pointerId: 2 }, 1), 'ignore');
  assert.equal(pointerStep({ type: 'pointercancel', pointerId: 1 }, 1), 'cancel');
  assert.equal(pointerStep({ type: 'pointerdown', pointerId: 1 }, 1), 'repress');
  assert.equal(pointerStep({ type: 'blur' }, 1), 'blur');
});

test('followPointer：window 没收到 pointerup 时，下一次不按键的移动就收尾，且只收一次、监听全撤', () => {
  withFakeWindow((win) => {
    const moves = [];
    const ends = [];
    followPointer({ pointerId: 1 }, { move: (e) => moves.push(e.clientX), end: (r) => ends.push(r) });
    win.dispatchEvent(ev('pointermove', { pointerId: 1, buttons: 1, clientX: 30 }));
    // 松手落在跨站 iframe 上：这里收不到 pointerup；鼠标回到页面时移动不带主键
    win.dispatchEvent(ev('pointermove', { pointerId: 1, buttons: 0, clientX: 60 }));
    win.dispatchEvent(ev('pointermove', { pointerId: 1, buttons: 0, clientX: 90 }));
    win.dispatchEvent(ev('pointerup', { pointerId: 1 }));
    assert.deepEqual(moves, [30], '收尾以后的移动不再拖标签');
    assert.deepEqual(ends, ['released'], '只收尾一次，旧的松手不会再提交停靠');
  });
});

test('followPointer：拖到一半切走窗口、页面藏起来、又按了一次，都按取消收尾', () => {
  for (const [name, fire] of [
    ['blur', (win) => win.dispatchEvent(ev('blur'))],
    ['hidden', (win, doc) => {
      doc.visibilityState = 'hidden';
      doc.dispatchEvent(ev('visibilitychange'));
    }],
    ['repress', (win) => win.dispatchEvent(ev('pointerdown', { pointerId: 1, buttons: 1 }))],
    ['cancel', (win) => win.dispatchEvent(ev('pointercancel', { pointerId: 1 }))],
  ]) {
    withFakeWindow((win, doc) => {
      const ends = [];
      followPointer({ pointerId: 1 }, { move: () => {}, end: (r) => ends.push(r) });
      fire(win, doc);
      win.dispatchEvent(ev('pointerup', { pointerId: 1 }));
      assert.deepEqual(ends, [name], `${name} 之后的松手不再算这一次`);
    });
  }
});

test('followPointer：正常松手收一次；capture 抓到的指针收尾时放开', () => {
  withFakeWindow((win) => {
    const calls = [];
    const el = {
      held: false,
      setPointerCapture(id) { calls.push(`set:${id}`); this.held = true; },
      hasPointerCapture() { return this.held; },
      releasePointerCapture(id) { calls.push(`release:${id}`); this.held = false; },
    };
    const ends = [];
    const s = followPointer({ pointerId: 7 }, { move: () => {}, end: (r) => ends.push(r) });
    s.capture(el);
    win.dispatchEvent(ev('pointerup', { pointerId: 7 }));
    win.dispatchEvent(ev('pointerup', { pointerId: 7 }));
    assert.deepEqual(ends, ['up']);
    assert.deepEqual(calls, ['set:7', 'release:7']);
  });
});

test('拖拽代码不再自己在 window 上等 pointerup：标签换位、跨组移签与分隔条都经 followPointer 收尾', () => {
  for (const name of ['PaneTabBar.tsx', 'SplitChrome.tsx']) {
    const src = readCv(name);
    assert.doesNotMatch(src, /addEventListener\('pointer(up|cancel|move)'/u, `${name} 不能再挂裸 window 指针监听`);
    assert.match(src, /followPointer\(e\.nativeEvent/u, `${name} 的拖拽要从 followPointer 开始`);
  }
  const bar = readCv('PaneTabBar.tsx');
  // 手抖过 6px 不算吞点击：仅在同栏拖拽真换了位或拖出标签栏进入分屏停靠时才拦松手后的 click
  const threshold = bar.match(/if \(Math\.hypot\(ev\.clientX - startX, ev\.clientY - startY\) < DRAG_THRESHOLD\) return;([\s\S]*?)if \(outsideBar && !dockSession\)/u);
  assert.ok(threshold, '应保留 6px 起拖阈值且过阈值后先判是否拖出栏或进入同栏重排');
  assert.doesNotMatch(threshold[1], /suppressClickRef\.current = true/u, '过阈值不能直接吞点击');
  assert.match(bar, /if \(plan\.targetIdx !== active\.fromIdx\) suppressClickRef\.current = true;/u, '同栏重排仅在真换槽位时拦点击');
  assert.match(bar, /suppressClickRef\.current = true;[\s\S]{0,200}session\?\.capture\(barRef\.current\);[\s\S]{0,40}dockSession = startSplitPointerDrag/u, '进入分屏拖拽时拦点击并把指针抓在标签栏上');
  assert.match(bar, /dockSession\.finish\(reason !== 'up'\)/u, '取消收尾不提交停靠');
});

test('分屏开着、停在搜索或话题列表这类不进分屏的页面：点标签要离开这一页回到那一格', () => {
  const split = openBesidePure(createInitialPaneLayout(), { kind: 'topic', key: 't1' });
  const loc = (pathname, search = '', hash = '') => ({ pathname, search, hash });
  assert.equal(paneFocusUrl(loc('/search', '?q=x'), split, true), '/topics/t1', '/search 上点标签：去那一格');
  assert.equal(paneFocusUrl(loc('/topics'), split, true), '/topics/t1');
  assert.equal(paneFocusUrl(loc('/schedules'), split, true), '/topics/t1');
  assert.equal(paneFocusUrl(loc('/search', '?q=x'), split, false), null, '关签、改布局时留在非分屏原页');
  assert.equal(paneFocusUrl(loc('/new'), split, true), '/topics/t1', '/new 已接入分屏，点标签跟到聚焦格');
  assert.equal(paneFocusUrl(loc('/new'), split, false), '/topics/t1', '/new 已接入分屏，关签后地址跟回聚焦格');
  assert.equal(paneFocusUrl(loc('/'), split, true), '/topics/t1', '分屏页上跟成聚焦格的地址');
  assert.equal(paneFocusUrl(loc('/topics/t1'), split, true), null, '已经在那一格就不动');

  const bar = readCv('PaneTabBar.tsx');
  const focus = bar.match(/const activateTab = useCallback\([\s\S]*?\n\s*\}, \[/u);
  assert.ok(focus, 'PaneTabBar 应有 activateTab');
  assert.match(focus[0], /paneFocusUrl\([^)]*, res\.state, true\)/u, '点标签要按 leave=true 取地址');
  assert.match(focus[0], /void nav\(nextUrl/u);
});

test('划词浮条不越过滚动区上沿：选区顶部压在页头下面时改放到选区下方，不盖顶部标签栏', () => {
  const rect = { left: 600, width: 400, top: 70, bottom: 360 };
  const viewport = { width: 1440, height: 900 };
  const old = clampSelectionCoords(rect, viewport);
  assert.equal(old.y, 62, '不给上沿时照旧放在选区上方');
  const safe = clampSelectionCoords(rect, { ...viewport, top: 136 });
  assert.ok(safe.y - 40 >= 136, `浮条整条要在滚动区里（y=${safe.y}）`);
  const roomy = clampSelectionCoords({ ...rect, top: 400, bottom: 460 }, { ...viewport, top: 136 });
  assert.equal(roomy.y, 392, '上方够放时照旧放在选区上方');
  const phone = clampSelectionCoords({ left: 8, width: 30, top: 20, bottom: 44 }, { width: 390, height: 844 });
  assert.ok(phone.y >= 48, '手机顶部选区照旧放到下方');

  assert.match(readCv('SelectionToolbar.tsx'), /clampSelectionCoords\(rect, \{ \.\.\.viewport, top: feedRoot\?\.getBoundingClientRect\(\)\.top \?\? 0 \}\)/u);
  assert.match(readCv('ArtifactRenderers.tsx'), /top: scrollRef\.current\?\.getBoundingClientRect\(\)\.top \?\? 0/u);
  assert.match(readCv('NoteBody.tsx'), /top: readScrollRef\.current\?\.getBoundingClientRect\(\)\.top \?\? 0/u);
});

test('按着 Option 点标签：按下时不收 +1..+9 角标（一收标签就挪位，点击落空）', () => {
  const bar = readCv('PaneTabBar.tsx');
  assert.match(bar, /const clearUnlessAlt = \(e: PointerEvent\): void => \{\n\s*if \(!e\.altKey\) setAltHeldGlobal\(false\);/u);
  assert.match(bar, /window\.addEventListener\('pointerdown', clearUnlessAlt, true\);/u);
  assert.doesNotMatch(bar, /window\.addEventListener\('pointerdown', clear, true\);/u);
});

test('轻菜单默认不模态：开着菜单时点工作标签，关菜单和切签一下完成', () => {
  const menu = readClient('components/ui/menu.tsx');
  assert.match(menu, /export function Menu\(\{ modal = false, \.\.\.props \}/u);
  assert.match(menu, /<BaseMenu\.Root \{\.\.\.props\} modal=\{modal\}/u);
  const select = readClient('components/ui/select.tsx');
  assert.match(select, /modal = false/u, 'Select 默认也应非模态，避免展开下拉时铺全屏透明罩吞掉外部第一下点击');
  assert.match(select, /<BaseSelect\.Root<Value, Multiple>[\s\S]*modal=\{modal\}/u);
});
