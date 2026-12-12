// 分享弹窗的长图预览不闪：开着弹窗时背景轮询每两三秒给一份新的 allRounds（内容没变），长图一次都不重画；
// 换浅深色、点单条还原这类真要重画时，旧图一直留在预览区，新图叠在它后面加载解码好才换上，换上以后才释放旧的 blob 地址。
//
// ShareModal.tsx 原样用 TypeScript 转成 JS 来跑：react 换成下面这个小钩子运行时（和 React 一样按 Object.is 比依赖数组），
// 画长图、网络、图标、弹层外壳换成桩，脱敏、轮次格式和预览指纹用真模块。比的就是组件里 useMemo、useEffect 的依赖接线：
// 以前涂红和还原的 Set 每次轮询都是新对象，长图跟着每次重画，这里的“重画次数为 0”就过不了。
// 跑：npm run test:share-preview
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import ts from 'typescript';
import { LongImagePreview, idsKey, idsOf, longImageKey } from '../client/src/cv/sharePreview.ts';

const CV = new URL('../client/src/cv/', import.meta.url);
const MODAL = new URL('ShareModal.tsx', CV).href;
const PICKER = new URL('SharePicker.tsx', CV).href;

// ---- 只认依赖数组的小钩子运行时：一次只挂一个组件 ----
const hooks = { current: null };
const depsMoved = (prev, next) => !prev || !next || prev.length !== next.length || prev.some((v, k) => !Object.is(v, next[k]));
const slotOf = () => {
  const s = hooks.current;
  const k = s.i;
  s.i += 1;
  return [s, k];
};
const useEffect = (fn, deps) => {
  const [s, k] = slotOf();
  const slot = s.slots[k] ?? (s.slots[k] = { deps: null, cleanup: undefined });
  if (slot.deps && deps && !depsMoved(slot.deps, deps)) return;
  slot.deps = deps ?? null;
  s.effects.push(() => {
    slot.cleanup?.();
    const back = fn();
    slot.cleanup = typeof back === 'function' ? back : undefined;
  });
};
const useMemo = (fn, deps) => {
  const [s, k] = slotOf();
  const slot = s.slots[k];
  if (slot && !depsMoved(slot.deps, deps)) return slot.value;
  const value = fn();
  s.slots[k] = { value, deps };
  return value;
};
globalThis.__fakeReact = {
  Fragment: 'Fragment',
  useState(init) {
    const [s, k] = slotOf();
    let slot = s.slots[k];
    if (!slot) {
      slot = { value: typeof init === 'function' ? init() : init };
      slot.set = (v) => {
        const next = typeof v === 'function' ? v(slot.value) : v;
        if (Object.is(next, slot.value)) return;
        slot.value = next;
        s.dirty = true;
      };
      s.slots[k] = slot;
    }
    return [slot.value, slot.set];
  },
  useMemo,
  useCallback: (fn, deps) => useMemo(() => fn, deps),
  useRef: (v) => useMemo(() => ({ current: v }), []),
  useEffect,
  useLayoutEffect: useEffect,
};

// ---- 弹窗之外的东西：画长图、blob 地址、Image、window ----
const box = {
  draws: 0,
  lastDraw: null,
  hold: false,
  release: null,
  made: [],
  revoked: [],
  keydownAdds: 0,
  keydownHandlers: new Set(),
  pick: null,
  wide: true,
  toasts: [],
};
globalThis.__shareBox = box;
box.draw = (doc, opts) => {
  box.draws += 1;
  box.lastDraw = { doc, opts };
  const result = {
    blob: new Blob(['png']),
    width: opts.width,
    height: 400,
    blocks: [{ id: 'b0', x: 0, y: 0, w: 10, h: 10, label: '第 1 段', redacted: false }],
  };
  if (!box.hold) return Promise.resolve(result);
  return new Promise((resolve) => {
    box.release = () => resolve(result);
  });
};
URL.createObjectURL = () => {
  const url = `blob:share-test/${box.made.length + 1}`;
  box.made.push(url);
  return url;
};
URL.revokeObjectURL = (url) => {
  box.revoked.push(url);
};
globalThis.window = {
  addEventListener: (type, fn) => {
    if (type === 'keydown') {
      box.keydownAdds += 1;
      box.keydownHandlers.add(fn);
    }
  },
  removeEventListener: (type, fn) => {
    if (type === 'keydown') box.keydownHandlers.delete(fn);
  },
  setTimeout,
  clearTimeout,
  location: { origin: 'http://localhost' },
};
globalThis.document = { activeElement: null, querySelector: () => null };

const lucideNames = (url) => /import\s*\{([^}]*)\}\s*from\s*'lucide-react'/u.exec(readFileSync(new URL(url), 'utf8'))[1]
  .split(',')
  .map((name) => name.trim().split(/\s+as\s+/u)[0])
  .filter(Boolean);
const lucide = [...new Set([...lucideNames(MODAL), ...lucideNames(PICKER)])];
const STUBS = {
  react: 'const R = globalThis.__fakeReact; export default R; export const { useState, useMemo, useCallback, useRef, useEffect, useLayoutEffect, memo } = R;',
  'react/jsx-runtime': 'export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx; export const Fragment = "Fragment";',
  'react-dom': 'export const createPortal = (node) => node;',
  'lucide-react': lucide.map((name) => `export const ${name} = () => null;`).join('\n'),
  '@tanstack/react-query': 'export const useQueryClient = () => ({});',
  sonner: 'const note = (m) => globalThis.__shareBox.toasts.push(String(m)); export const toast = Object.assign(note, { error: note, success: note, message: note });',
  '@lark-apaas/client-toolkit/utils/getAxiosForBackend': 'export const axiosForBackend = async () => { throw new Error("测试里不拉图"); };',
  '@shared/shareHtml': 'export const renderShareDocument = () => { globalThis.__shareBox.webRenders += 1; return ""; }; export const renderDocPreview = () => { globalThis.__shareBox.docRenders += 1; return ""; };',
  '@client/src/api/workbench': 'export const createShare = async () => ({}); export const deleteShare = async () => {}; export const fetchShares = async () => [];',
  '@client/src/hooks/use-workbench': 'export const newOpId = () => "op";',
  '@client/src/lib/clipboard': 'export const copyText = async () => true;',
  '@client/src/hooks/use-breakpoint': 'export const useIsDesktop = () => true; export const useIsWide = () => globalThis.__shareBox.wide;',
  './sendOp': 'export const sendOp = async () => ({ phase: "done" });',
  './longImage': 'export const renderLongImageWithLayout = (doc, opts) => globalThis.__shareBox.draw(doc, opts);',
  './bgInert': 'export const useBackgroundInert = () => {};',
  './useFloatingPop': 'export const portalRoot = () => null;',
  './m/Sheet': 'export const Sheet = () => null;',
  './SharePicker': 'export const SharePicker = (props) => { globalThis.__shareBox.pick = props.onPick; return null; };',
  './RoleAvatar': 'export const pictureUrl = () => undefined; export const TopicBadge = () => null;',
  '@/components/ui/dialog': 'export const Dialog = ({ children }) => children; export const DialogContent = ({ children, className }) => ({ type: "div", props: { className, children } }); export const DialogFullscreenContent = ({ children, className }) => ({ type: "div", props: { className, children } });',
  '@/components/ui/portal': 'export const RouteCloseGuard = () => null; export const cvContainer = () => null; export const usePaneClose = ({ onOpenChange }) => ({ onOpenChange, actionsRef: { current: null } });',
  './share.css': 'export {};',
  './m/board-settings.css': 'export {};',
};
const REAL = new Set(['./shareRedact', './shareFormat', './sharePreview']);

registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL !== MODAL && context.parentURL !== PICKER) return next(specifier, context);
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    if (REAL.has(specifier)) return { url: new URL(`${specifier.slice(2)}.ts`, CV).href, shortCircuit: true };
    throw new Error(`ShareModal/SharePicker 多了依赖 ${specifier}：在 share-preview.test.mjs 的 STUBS 里给它一个桩`);
  },
  load(url, context, next) {
    if (url !== MODAL && url !== PICKER) return next(url, context);
    const out = ts.transpileModule(readFileSync(new URL(url), 'utf8'), {
      fileName: url === MODAL ? 'ShareModal.tsx' : 'SharePicker.tsx',
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    });
    return { format: 'module', source: out.outputText, shortCircuit: true };
  },
});

globalThis.__fakeReact.memo = (fn) => fn;
const { ShareModal } = await import(MODAL);
const { SharePicker } = await import(PICKER);

// ---- 渲染出来的元素树 ----
function* walk(node) {
  if (node === null || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) yield* walk(child);
    return;
  }
  yield node;
  yield* walk(node.props?.children);
}
const textOf = (node) => {
  if (node === null || node === undefined || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  return textOf(node.props?.children);
};
// 预览区第一张 img 是看得到的，叠在后面加载的下一张带 shm-img-next
const imgOf = (tree) => [...walk(tree)].find((n) => n.type === 'img');
const pendingOf = (tree) => [...walk(tree)].find((n) => n.type === 'img' && n.props.className === 'shm-img-next');
const busyPlaceholder = (tree) => [...walk(tree)].some((n) => n.type === 'p' && textOf(n).includes('正在渲染'));

function mount(first) {
  const state = { slots: [], effects: [], dirty: false, i: 0 };
  let props = first;
  let tree = null;
  let dialogOnOpenChange = null;
  const dialogEscHandler = (ev) => {
    if (ev.key !== 'Escape' || ev.defaultPrevented || ev.isComposing || ev.keyCode === 229) return;
    if (typeof dialogOnOpenChange !== 'function') return;
    const prevActive = globalThis.document?.activeElement;
    if (globalThis.document && ev.target) globalThis.document.activeElement = ev.target;
    let cancelled = false;
    try {
      dialogOnOpenChange(false, { reason: 'escape-key', cancel: () => { cancelled = true; } });
    } finally {
      if (globalThis.document && ev.target) globalThis.document.activeElement = prevActive;
    }
    ev.preventDefault?.();
    if (!cancelled) ev.stopPropagation?.();
  };
  box.keydownHandlers.add(dialogEscHandler);
  const commit = () => {
    hooks.current = state;
    for (let n = 0; n < 20; n += 1) {
      state.i = 0;
      state.dirty = false;
      tree = ShareModal(props);
      const dlg = [...walk(tree)].find((node) => typeof node.type === 'function' && typeof node.props?.onOpenChange === 'function');
      dialogOnOpenChange = dlg?.props.onOpenChange ?? null;
      state.effects.splice(0).forEach((run) => run());
      if (!state.dirty) return;
    }
    throw new Error('ShareModal 停不下来，一直在重渲染');
  };
  const settle = async () => {
    for (let n = 0; n < 12; n += 1) {
      await new Promise((resolve) => setImmediate(resolve));
      if (state.dirty) commit();
    }
  };
  commit();
  return {
    get tree() {
      return tree;
    },
    settle,
    async rerender(next) {
      props = { ...props, ...next };
      commit();
      await settle();
    },
    async click(label) {
      const btn = [...walk(tree)].find((n) => n.type === 'button' && textOf(n).includes(label));
      assert.ok(btn, `找不到按钮“${label}”`);
      btn.props.onClick({ target: { closest: () => null } });
      commit();
      await settle();
    },
    // 正在加载的那张 img 加载完（浏览器的 load 事件，decode 直接成功）；没有在等加载的就什么也不做，换图的每一步由用例自己断言
    async imgLoaded() {
      const img = [...walk(tree)].find((n) => n.type === 'img' && n.props.onLoad);
      img?.props.onLoad({ currentTarget: { decode: () => Promise.resolve() } });
      await settle();
    },
    unmount() {
      box.keydownHandlers.delete(dialogEscHandler);
      state.slots.forEach((slot) => slot?.cleanup?.());
    },
  };
}

const mail = ['demo.owner', 'example.com'].join('@');
const turn = (key, body, extra = {}) => ({ key, seq: 1, role: 'agent', body, status: 'done', started_at: 1_765_000_000, ended_at: 1_765_000_060, ...extra });
const ROUNDS = [
  { key: 'r1', seq: 1, who: '负责人', owner: [turn('o1', '看看推理档位', { role: 'owner' })], agent: turn('a1', `档位已经排查完，联系人 ${mail}`) },
  { key: 'r2', seq: 2, who: '负责人', owner: [turn('o2', '再看一下', { role: 'owner' })], agent: turn('a2', '第二轮的回答') },
];
// 背景每轮询一次：一份内容一样、引用全新的轮次数组，还有一个新的 onClose
const poll = () => ({ allRounds: structuredClone(ROUNDS), onClose: () => {} });
const reset = () => {
  box.keydownHandlers.clear();
  Object.assign(box, { draws: 0, lastDraw: null, hold: false, release: null, made: [], revoked: [], keydownAdds: 0, pick: null, wide: true, toasts: [], docRenders: 0, webRenders: 0 });
};
const open = async () => {
  reset();
  const modal = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r1', ...poll() });
  await modal.settle();
  return modal;
};

test('开着弹窗背景连续轮询 30 次：长图重画 0 次、blob 地址不换、预览区不出“正在渲染”', async () => {
  const modal = await open();
  assert.equal(box.draws, 1, '打开时画一次');
  const shown = imgOf(modal.tree)?.props.src;
  assert.equal(shown, box.made[0]);
  const listeners = box.keydownAdds;
  for (let n = 0; n < 30; n += 1) {
    await modal.rerender(poll());
    assert.equal(busyPlaceholder(modal.tree), false, `第 ${n + 1} 次轮询时预览区换成了“正在渲染”`);
  }
  assert.equal(box.draws - 1, 0, `背景轮询 30 次长图重画了 ${box.draws - 1} 次，应为 0`);
  assert.equal(box.made.length, 1, '轮询时不应再生成新的 blob 地址');
  assert.deepEqual(box.revoked, [], '轮询时不应释放正在显示的图');
  assert.equal(imgOf(modal.tree)?.props.src, shown);
  assert.equal(box.keydownAdds, listeners, 'onClose 每次换新函数时不应重新挂 Esc 监听');
  modal.unmount();
});

test('单条还原生效时背景轮询也不重画（还原集合非空的那条路）', async () => {
  const modal = await open();
  await modal.click('单条核对');
  await modal.click('还原此条');
  assert.equal(box.draws, 2, '点还原此条重画一次');
  await modal.imgLoaded();
  for (let n = 0; n < 20; n += 1) await modal.rerender(poll());
  assert.equal(box.draws, 2, `还原后背景轮询 20 次又重画了 ${box.draws - 2} 次`);
  assert.equal(box.toasts.length, 0, box.toasts.join('；'));
  modal.unmount();
});

test('换浅深色：画新图时旧图留在预览区，新图在后面加载好才换上、换上后才释放旧地址；关弹窗全部释放', async () => {
  const modal = await open();
  const first = imgOf(modal.tree).props.src;
  await modal.imgLoaded();
  box.hold = true;
  await modal.click('浅色');
  assert.equal(box.draws, 2, '换浅色重画一次');
  assert.equal(busyPlaceholder(modal.tree), false, '画新图期间不应把旧图换成“正在渲染”占位');
  assert.equal(imgOf(modal.tree)?.props.src, first, '画新图期间旧图要留在预览区');
  box.release();
  await modal.settle();
  assert.equal(imgOf(modal.tree)?.props.src, first, '新图还在加载时看得到的仍是旧图');
  const second = pendingOf(modal.tree)?.props.src;
  assert.ok(second && second !== first, '新图叠在旧图后面加载');
  assert.deepEqual(box.revoked, [], '新图还没换上之前不能释放旧地址');
  await modal.imgLoaded();
  assert.equal(imgOf(modal.tree)?.props.src, second, '新图加载解码好后换上');
  assert.equal(pendingOf(modal.tree), undefined);
  assert.deepEqual(box.revoked, [first], '新图换上以后释放旧地址');
  for (let n = 0; n < 10; n += 1) await modal.rerender(poll());
  assert.equal(box.draws, 2, '换完主题后背景轮询不再重画');
  modal.unmount();
  assert.deepEqual(box.revoked, [first, second], '关弹窗释放屏幕上的图');
});

test('选中轮次的正文真变了才重画，切去别的页签再切回来不重画', async () => {
  const modal = await open();
  const changed = structuredClone(ROUNDS);
  changed[0].agent.body = '档位已经排查完，结论改了';
  await modal.rerender({ allRounds: changed });
  assert.equal(box.draws, 2, '选中那轮的回答改了要重画');
  const other = structuredClone(changed);
  other[1].agent.body = '没选中的那轮改了';
  await modal.rerender({ allRounds: other });
  assert.equal(box.draws, 2, '没选中的轮次变了不重画');
  await modal.click('飞书文档');
  await modal.click('长图');
  assert.equal(box.draws, 2, '切回长图页签时内容没变不重画');
  modal.unmount();
});

test('选中正在回答的那一轮：背景轮询正文一直变长，飞书文档和网页两个预览都不重算（不会整页重载、滚回顶上）', async () => {
  reset();
  const live = () => {
    const rounds = structuredClone(ROUNDS);
    rounds[0].agent.status = 'running';
    return rounds;
  };
  const modal = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r1', allRounds: live(), onClose: () => {} });
  await modal.settle();
  await modal.click('飞书文档');
  const docs = box.docRenders;
  for (let n = 1; n <= 10; n += 1) {
    const rounds = live();
    rounds[0].agent.body += '还在写'.repeat(n);
    await modal.rerender({ allRounds: rounds, onClose: () => {} });
  }
  assert.equal(box.docRenders, docs, `飞书文档预览重算了 ${box.docRenders - docs} 次`);
  await modal.click('网页');
  const webs = box.webRenders;
  for (let n = 1; n <= 10; n += 1) {
    const rounds = live();
    rounds[0].agent.body += '又写了'.repeat(n);
    await modal.rerender({ allRounds: rounds, onClose: () => {} });
  }
  assert.equal(box.webRenders, webs, `网页预览重算了 ${box.webRenders - webs} 次`);
  modal.unmount();
});

test('预览指纹只看内容：同样的 id 不同集合对象、不同顺序写法一样；只留有效 id', () => {
  const a = new Set(['t1-b2', 't0-b1']);
  const b = new Set(['t0-b1', 't1-b2']);
  assert.equal(idsKey(a), idsKey(b));
  assert.equal(idsKey(a, new Set(['t0-b1'])), JSON.stringify(['t0-b1']));
  assert.deepEqual([...idsOf(idsKey(a))].sort(), ['t0-b1', 't1-b2']);
  const parts = { rounds: 'sig', title: '标题', subtitle: '副', theme: 'dark', width: 740, autoRedact: true, redacted: idsKey(a), restored: idsKey(new Set()) };
  assert.equal(longImageKey(parts), longImageKey({ ...parts, redacted: idsKey(b) }));
  assert.notEqual(longImageKey(parts), longImageKey({ ...parts, theme: 'light' }));
  assert.notEqual(longImageKey(parts), longImageKey({ ...parts, width: 420 }));
});

test('预览账本：同一指纹不重复要、晚到的旧结果作废、失败可重要、旧图等新图显示后再放', () => {
  reset();
  const preview = new LongImagePreview();
  const s1 = preview.ask('k1');
  assert.ok(s1 > 0);
  assert.equal(preview.ask('k1'), 0, '同一指纹在画或画好了不再要');
  const s2 = preview.ask('k2');
  assert.equal(preview.latest(s1), false);
  assert.equal(preview.latest(s2), true);
  preview.failed(s2);
  assert.ok(preview.ask('k2') > 0, '画失败的指纹下次还能再要');
  preview.stage('u1');
  preview.showing('u1');
  preview.stage('u2');
  preview.stage('u3');
  preview.showing('u2');
  assert.deepEqual(box.revoked, [], '屏幕上换上的不是最新那张时先不放');
  preview.showing('u3');
  assert.deepEqual(box.revoked, ['u1', 'u2']);
  preview.close();
  assert.deepEqual(box.revoked, ['u1', 'u2', 'u3']);
});

test('ShareModal 焦点在标题框或搜索框时按 Esc 先失焦/清词，不直接关闭弹窗；非输入焦点与抽屉照常逐层收起', async () => {
  reset();
  let closed = 0;
  const modal = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r2', allRounds: structuredClone(ROUNDS), onClose: () => { closed += 1; } });
  await modal.settle();

  const dispatchWinEsc = (extra = {}) => {
    const ev = {
      key: 'Escape',
      isComposing: false,
      keyCode: 27,
      defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() {},
      ...extra,
    };
    for (const fn of [...box.keydownHandlers]) fn(ev);
    return ev;
  };

  // 1) 焦点在标题输入框时按 Esc：只失焦并阻断冒泡，不关整个弹窗
  const titleNode = [...walk(modal.tree)].find((n) => n.type === 'input' && n.props?.id === 'shm-title');
  assert.ok(titleNode, '应渲染标题输入框 #shm-title');
  let titleBlurred = 0;
  const titleEl = { tagName: 'INPUT', type: 'text', blur() { titleBlurred += 1; } };
  let titleStopped = false;
  let titlePrevented = false;
  titleNode.props.onKeyDown?.({
    key: 'Escape',
    keyCode: 27,
    nativeEvent: { isComposing: false },
    currentTarget: titleEl,
    preventDefault() { titlePrevented = true; },
    stopPropagation() { titleStopped = true; },
  });
  const winAfterTitle = dispatchWinEsc({ target: titleEl, defaultPrevented: titlePrevented });
  assert.equal(closed, 0, '标题框内按 Esc 不得关闭整个分享弹窗');
  assert.equal(titleBlurred, 1, '标题框内按 Esc 应先失焦');
  assert.equal(winAfterTitle.defaultPrevented, true, '标题框内 Esc 须标记 defaultPrevented 防冒泡关底层的 Sheet/弹窗');
  assert.equal(titleStopped, true, '标题框内 Esc 须阻断向上传播');

  // 2) 焦点在搜索框（经 window 事件）按 Esc：同样失焦且不关弹窗
  let searchBlurred = 0;
  const searchEl = { tagName: 'INPUT', type: 'search', blur() { searchBlurred += 1; } };
  const evSearch = dispatchWinEsc({ target: searchEl });
  assert.equal(closed, 0, '搜索框内按 Esc 不得关闭整个分享弹窗');
  assert.equal(searchBlurred, 1, '搜索框内按 Esc 应失焦');
  assert.equal(evSearch.defaultPrevented, true);

  // 3) 中文输入法组字中按 Esc：不失焦也不关弹窗
  let imeBlurred = 0;
  dispatchWinEsc({ target: { tagName: 'INPUT', type: 'text', blur() { imeBlurred += 1; } }, isComposing: true });
  dispatchWinEsc({ target: { tagName: 'INPUT', type: 'text', blur() { imeBlurred += 1; } }, keyCode: 229 });
  assert.equal(imeBlurred, 0);
  assert.equal(closed, 0);

  // 4) 焦点不在文本输入控件（如普通按钮或复选开关）时按 Esc：正常关闭弹窗
  dispatchWinEsc({ target: { tagName: 'INPUT', type: 'checkbox' } });
  assert.equal(closed, 1, '非文本输入控件按 Esc 应照常关闭弹窗');
  modal.unmount();

  // 5) 窄屏抽屉打开时：焦点在输入框按 Esc 不关抽屉也不关弹窗，焦点离开输入框后再按先关抽屉、再按关弹窗
  reset();
  box.wide = false;
  let narrowClosed = 0;
  const narrow = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r2', allRounds: structuredClone(ROUNDS), onClose: () => { narrowClosed += 1; } });
  await narrow.settle();
  await narrow.click('改');
  assert.ok([...walk(narrow.tree)].some((n) => n.props?.className === 'shm-drawer'), '点“改”后应打开选轮次抽屉');
  let drawerSearchBlurred = 0;
  dispatchWinEsc({ target: { tagName: 'INPUT', type: 'text', blur() { drawerSearchBlurred += 1; } } });
  assert.equal(drawerSearchBlurred, 1);
  assert.equal(narrowClosed, 0);
  assert.ok([...walk(narrow.tree)].some((n) => n.props?.className === 'shm-drawer'), '输入框按 Esc 失焦时抽屉先保持打开');
  dispatchWinEsc({ target: { tagName: 'DIV' } });
  await narrow.settle();
  assert.equal(narrowClosed, 0, '非输入焦点首按 Esc 应仅收起抽屉');
  assert.equal([...walk(narrow.tree)].some((n) => n.props?.className === 'shm-drawer'), false, '首按 Esc 后抽屉应已关闭');
  dispatchWinEsc({ target: { tagName: 'DIV' } });
  assert.equal(narrowClosed, 1, '再按 Esc 应关闭整个弹窗');
  narrow.unmount();
});

test('SharePicker 搜索框按 Esc：有词先清空留焦、空框再按失焦，两次均阻断冒泡不关弹窗', () => {
  const state = { slots: [], effects: [], dirty: false, i: 0 };
  let tree = null;
  const renderPicker = () => {
    hooks.current = state;
    for (let n = 0; n < 10; n += 1) {
      state.i = 0;
      state.dirty = false;
      tree = SharePicker({ rounds: structuredClone(ROUNDS), selected: ['r2'], initialKey: 'r2', onPick: () => {} });
      state.effects.splice(0).forEach((run) => run());
      if (!state.dirty) break;
    }
  };
  renderPicker();
  const findSearch = () => [...walk(tree)].find((n) => n.type === 'input' && n.props?.['aria-label'] === '搜索轮次里的字');
  let input = findSearch();
  assert.ok(input, 'SharePicker 应渲染轮次搜索框');

  // 输入关键词后首次按 Esc：清空关键词、不失焦、阻止冒泡和默认行为
  input.props.onChange({ target: { value: '第二轮' } });
  renderPicker();
  input = findSearch();
  assert.equal(input.props.value, '第二轮');
  let blurred = 0;
  let prevented = false;
  let stopped = false;
  assert.equal(typeof input.props.onKeyDown, 'function', '搜索框须绑定 onKeyDown 处理 Esc');
  input.props.onKeyDown({
    key: 'Escape',
    keyCode: 27,
    nativeEvent: { isComposing: false },
    currentTarget: { blur() { blurred += 1; } },
    preventDefault() { prevented = true; },
    stopPropagation() { stopped = true; },
  });
  renderPicker();
  input = findSearch();
  assert.equal(input.props.value, '', '有搜索词时按 Esc 应先清空搜索词');
  assert.equal(blurred, 0, '清空搜索词时保持聚焦便于继续搜');
  assert.equal(prevented, true);
  assert.equal(stopped, true);

  // 搜索框已空时再按 Esc：失焦并阻止冒泡，不误关整窗
  prevented = false;
  stopped = false;
  input.props.onKeyDown({
    key: 'Escape',
    keyCode: 27,
    nativeEvent: { isComposing: false },
    currentTarget: { blur() { blurred += 1; } },
    preventDefault() { prevented = true; },
    stopPropagation() { stopped = true; },
  });
  assert.equal(blurred, 1, '空搜索框再按 Esc 应失焦');
  assert.equal(prevented, true);
  assert.equal(stopped, true);
});

test('ShareModal 端到端防漂移与防闪屏共存：涂红第 2 轮后再增勾第 1 轮不漏原文，轮询 20 次仍零重画', async () => {
  reset();
  const modal = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r2', allRounds: structuredClone(ROUNDS), onClose: () => {} });
  await modal.settle();
  // 切到飞书文档页签展开逐块涂红，涂红第 2 轮的回答块
  await modal.click('飞书文档');
  await modal.click('逐块涂红');
  await modal.click('第二轮的回答');
  // 切回长图并往前加勾第 1 轮
  await modal.click('长图');
  const pickerNode = [...walk(modal.tree)].find((n) => typeof n.props?.onPick === 'function');
  assert.ok(pickerNode, 'ShareModal 应把 onPick 传给 SharePicker');
  pickerNode.props.onPick(['r1', 'r2']);
  await modal.rerender({});
  await modal.imgLoaded();

  const last = box.lastDraw;
  assert.ok(last, '增勾第 1 轮后应重画长图');
  assert.equal(last.doc.turns.length, 4, '选中 r1+r2 应有 4 条记录');
  const redactedSet = last.opts.redact.redactedBlocks;
  assert.equal(redactedSet.size, 1, '增勾第 1 轮后手动涂红计数应保持为 1');
  const [bid] = [...redactedSet];
  assert.ok(!bid.startsWith('t1:'), `涂红编号不应停留在下标 t1:*，实际为 ${bid}`);
  assert.ok(bid.includes('a2'), `涂红编号应稳定绑定第 2 轮回答 a2，实际为 ${bid}`);

  // 确认增勾后背景轮询 20 次仍 0 重画（不破坏防闪屏缓存）
  const drawsAfterPick = box.draws;
  for (let n = 0; n < 20; n += 1) await modal.rerender(poll());
  assert.equal(box.draws, drawsAfterPick, '带稳定涂红编号后背景轮询 20 次仍须零重画');
  modal.unmount();
});
