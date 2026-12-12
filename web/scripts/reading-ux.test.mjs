// 正文摘录浮钮、精读划词工具条、消息时间去向裁切与正文阅读排版防回归单测
// 跑：npm run test:reading-ux
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import ts from 'typescript';

import {
  clampSelectionCoords,
  isSelectionRectVisible,
} from '../client/src/cv/noteModel.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const CV = path.join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

function loadTsxPure(rel, mocks) {
  const src = readCv(rel);
  const transpiled = ts.transpileModule(src, {
    fileName: rel,
    compilerOptions: {
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const mod = { exports: {} };
  const fakeReq = (spec) => {
    if (Object.hasOwn(mocks, spec)) return mocks[spec];
    if (spec.endsWith('.css')) return {};
    return new Proxy({}, { get: (_t, p) => (p === '__esModule' ? true : () => null) });
  };
  new Function('require', 'module', 'exports', transpiled)(fakeReq, mod, mod.exports);
  return mod.exports;
}

const reactMock = {
  default: { memo: (c) => c, createContext: () => ({ Provider: () => null }) },
  memo: (c) => c,
  useCallback: (f) => f,
  useContext: () => null,
  useEffect: () => {},
  useLayoutEffect: () => {},
  useMemo: (f) => f(),
  useRef: (v) => ({ current: v }),
  useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
};

test('1. 摘录浮钮定位：宽栏仅放段落外侧且与所有字符框零相交，窄栏 515 与手机 390 返回 null 不压字', () => {
  const md = loadTsxPure('Md.tsx', {
    react: reactMock,
    'react/jsx-runtime': { jsx: () => null, jsxs: () => null, Fragment: () => null },
    '@client/src/lib/lru': { Lru: class Lru { get() {} set() {} } },
    './RichBody': { CodeBlock: () => null, RichBody: () => null, MdStreamingCtx: { Provider: () => null } },
  });
  assert.equal(typeof md.computeExcerptFloatPlacement, 'function');
  assert.equal(typeof md.rectsIntersect, 'function');

  // 1440 桌面宽栏（右侧留白 233px）：浮钮落在段落右缘外侧 +8px，且与正文块和字符矩形零相交
  const wide = md.computeExcerptFloatPlacement({
    blockRect: { left: 480, top: 320, right: 1180, bottom: 392, width: 700, height: 72 },
    feedRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    feedClientWidth: 1184,
    wrapRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    textRects: [
      { left: 480, top: 320, right: 1178, bottom: 344, width: 698, height: 24 },
      { left: 480, top: 344, right: 1020, bottom: 368, width: 540, height: 24 },
    ],
    isMobile: false,
  });
  assert.ok(wide, '宽栏右侧独立留白足够时应定位出段旁浮钮');
  assert.ok(wide.vpLeft >= 1188, `浮钮左缘须严格落在段落右缘外侧（实际 vpLeft=${wide.vpLeft}）`);
  assert.equal(
    md.rectsIntersect(
      { left: wide.vpLeft, top: wide.vpTop, right: wide.vpRight, bottom: wide.vpBottom, width: 64, height: 24 },
      { left: 480, top: 320, right: 1178, bottom: 344, width: 698, height: 24 },
      0,
    ),
    false,
    '浮钮与正文字符矩形交集必须为零',
  );

  // 515 窄分屏窗格（右侧仅 24px padding，放不下 64px 浮钮）：绝不往段落内部回缩
  const split515 = md.computeExcerptFloatPlacement({
    blockRect: { left: 76, top: 320, right: 543, bottom: 392, width: 467, height: 72 },
    feedRect: { left: 52, top: 56, right: 567, bottom: 820, width: 515, height: 764 },
    feedClientWidth: 515,
    wrapRect: { left: 52, top: 56, right: 567, bottom: 820, width: 515, height: 764 },
    textRects: [{ left: 76, top: 320, right: 540, bottom: 344, width: 464, height: 24 }],
    isMobile: false,
  });
  assert.equal(split515, null, '515 分屏无独立外侧留白时不得显示浮钮');

  // 390 手机（isMobile=true）：永不弹浮钮
  const phone390 = md.computeExcerptFloatPlacement({
    blockRect: { left: 12, top: 320, right: 378, bottom: 420, width: 366, height: 100 },
    feedRect: { left: 0, top: 50, right: 390, bottom: 720, width: 390, height: 670 },
    feedClientWidth: 390,
    wrapRect: { left: 0, top: 50, right: 390, bottom: 720, width: 390, height: 670 },
    textRects: [{ left: 12, top: 320, right: 376, bottom: 345, width: 364, height: 25 }],
    isMobile: true,
  });
  assert.equal(phone390, null, '手机端不得显示压字摘录浮钮');

  // 即使外侧留白够宽，若某字符框溢出到按钮候选区也必须隐藏
  const overflowChar = md.computeExcerptFloatPlacement({
    blockRect: { left: 480, top: 320, right: 1180, bottom: 392, width: 700, height: 72 },
    feedRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    feedClientWidth: 1184,
    wrapRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    textRects: [{ left: 1170, top: 320, right: 1210, bottom: 344, width: 40, height: 24 }],
    isMobile: false,
  });
  assert.equal(overflowChar, null, '存在溢出字符与按钮相交时必须放弃显示');

  // 段落滚出视口外时返回 null
  const offscreen = md.computeExcerptFloatPlacement({
    blockRect: { left: 480, top: 10, right: 1180, bottom: 40, width: 700, height: 30 },
    feedRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    feedClientWidth: 1184,
    wrapRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    textRects: [],
    isMobile: false,
  });
  assert.equal(offscreen, null, '滚出滚动区可视范围的段落不展示浮钮');

  // 保留键盘入口：Conversation 监听 onKeyUp（跳过 Escape）触达划词条，ExcerptFloat 先判外侧留白再遍历字符并精准清理 focusout
  const convSrc = readCv('Conversation.tsx');
  const mdSrc = readCv('Md.tsx');
  assert.match(convSrc, /onKeyUp=\{room \|\| mode === 'topic'/u);
  assert.match(convSrc, /e\.key === 'Escape'/u, 'Conversation onKeyUp 与 keydown 须正确处理 Escape 防回弹');
  assert.match(convSrc, /selBarPressed/u, 'Conversation 须在点击划词条期间暂缓 selectionchange 卸载');
  assert.match(mdSrc, /addEventListener\('focusin'/u);
  assert.match(mdSrc, /e\.key !== 'Escape'/u);
  assert.match(mdSrc, /cur\.el\.contains\(next\)/u, 'ExcerptFloat focusout 须在焦点离开段落且非摘录钮时清理激活态');
  const earlyExitPos = mdSrc.indexOf('Math.ceil(blockRect.right + EXCERPT_GAP) + measuredW > usableRight');
  const collectCallPos = mdSrc.indexOf('textRects: collectBlockTextRects(blk)');
  assert.ok(earlyExitPos > 0 && collectCallPos > earlyExitPos, 'Md.tsx 须先判断右侧独立留白再执行 collectBlockTextRects 遍历');
});

test('2. 精读划词选区可见性、真实宽高夹紧与复用 SelectionToolbar（清除 sel-btn）', () => {
  const bounds = { left: 0, top: 96, right: 390, bottom: 844 };
  const vp = { width: 390, height: 844 };
  // 正常在视口内
  assert.equal(isSelectionRectVisible({ left: 16, top: 200, right: 180, bottom: 225, width: 164, height: 25 }, bounds, vp), true);
  // 滚出阅读容器上沿
  assert.equal(isSelectionRectVisible({ left: 16, top: 40, right: 180, bottom: 92, width: 164, height: 52 }, bounds, vp), false);
  // 滚出阅读容器下沿
  assert.equal(isSelectionRectVisible({ left: 16, top: 850, right: 180, bottom: 875, width: 164, height: 25 }, bounds, vp), false);
  // 宽工具条（324px）在 390 屏宽下居中夹紧，左右零裁切
  const phoneWideBar = clampSelectionCoords({ left: 10, width: 40, top: 108, bottom: 133 }, { width: 390, height: 844, top: 96, bottom: 844 }, 324, 52);
  assert.ok(phoneWideBar.x - 162 >= 8 && phoneWideBar.x + 162 <= 382, `324px 工具条须夹紧在 390px 内（x=${phoneWideBar.x}）`);
  assert.ok(phoneWideBar.y - 52 >= 133 + 8, `上方不够放时须落到选区下方且不压选区（y=${phoneWideBar.y}）`);
  // 1100 分屏左窗格（48..563）：靠近左缘选字时工具条不探出窗格盖住侧栏
  const splitLeftBar = clampSelectionCoords(
    { left: 72, width: 120, top: 220, bottom: 244 },
    { width: 1100, height: 900, left: 48, right: 563, top: 120, bottom: 890 },
    276,
    40,
  );
  assert.ok(splitLeftBar.x - 138 >= 56 && splitLeftBar.x + 138 <= 555, `分屏左格内工具条不得越出窗格（x=${splitLeftBar.x}）`);

  // resolveReadSelection 选区滚出容器时返回 null，在容器内时返回带 rect 快照的状态
  const selMod = loadTsxPure('SelectionToolbar.tsx', {
    react: reactMock,
    'react/jsx-runtime': { jsx: () => null, jsxs: () => null, Fragment: () => null },
    './noteModel': { clampSelectionCoords, isSelectionRectVisible },
    './noteExcerptCtx': { cleanNodeText: () => '', extractSelectionText: () => '', extractTurnContextFromElement: () => ({}) },
    './conversation-c.css': {},
  });
  const fakeRoot = {
    contains: () => true,
    getBoundingClientRect: () => ({ left: 0, top: 96, right: 390, bottom: 844, width: 390, height: 748 }),
  };
  const makeSel = (rect) => ({
    isCollapsed: false,
    rangeCount: 1,
    toString: () => '选中的段落文字',
    getRangeAt: () => ({
      commonAncestorContainer: {},
      getBoundingClientRect: () => rect,
    }),
  });
  const inView = selMod.resolveReadSelection(
    makeSel({ left: 20, top: 220, right: 180, bottom: 245, width: 160, height: 25 }),
    fakeRoot,
    { width: 390, height: 844, top: 96 },
  );
  assert.ok(inView && inView.text === '选中的段落文字' && inView.rect?.top === 220);
  const scrolledOut = selMod.resolveReadSelection(
    makeSel({ left: 20, top: -180, right: 180, bottom: -155, width: 160, height: 25 }),
    fakeRoot,
    { width: 390, height: 844, top: 96 },
  );
  assert.equal(scrolledOut, null, '选区滚出精读容器视口后必须返回 null 隐藏工具条');

  // NoteBody 必须复用 SelectionToolbar，彻底清掉旧 sel-btn，并监听滚动/ResizeObserver/失焦
  const noteSrc = readCv('NoteBody.tsx');
  assert.match(noteSrc, /<SelectionToolbar\b/u, 'NoteBody 必须复用通用 SelectionToolbar');
  assert.doesNotMatch(noteSrc, /className="sel-btn\b/u, 'NoteBody 不得残留无样式的 sel-btn');
  assert.match(noteSrc, /new ResizeObserver/u, 'NoteBody 须监听容器尺寸变化（分屏拖动）');
  assert.match(noteSrc, /root\.addEventListener\?\.\('scroll'|root\.addEventListener\('scroll'/u, 'NoteBody 须监听精读容器滚动');
  assert.match(noteSrc, /addEventListener\('selectionchange'/u, 'NoteBody 须监听选区变化与失焦');
  assert.match(noteSrc, /window\.addEventListener\('blur'/u, 'NoteBody 须监听窗口失焦');
  assert.match(noteSrc, /tocOpen\s*\|\|\s*hasAiEdit/u, '目录或改写弹层开启时须暂停并隐藏划词条，避免遮挡菜单项');
});

test('3. 消息时间与去向裁切：时间独占短列、去向 minmax(0,1fr)、最多两行且点击原地看全称', () => {
  const turnSrc = readCv('chatTurn.tsx');
  const roomBitsSrc = readCv('RoomBits.tsx');
  assert.match(turnSrc, /tm-has-route/u);
  assert.match(turnSrc, /className="tm-time short"/u);
  assert.match(roomBitsSrc, /aria-expanded=\{expanded\}/u, 'RouteWho 须支持点击展开全称并输出 aria-expanded');
  assert.match(roomBitsSrc, /aria-label=\{t\.route\}/u, 'RouteWho 须提供 aria-label={t.route}');
  assert.match(roomBitsSrc, /className=\{`rt rt-btn/u);

  const chatRoot = postcss.parse(readCv('chat-v4.css'));
  const collabRoot = postcss.parse(readCv('collab.css'));
  const declsOf = (root, sel) => {
    const out = new Map();
    root.walkRules((r) => {
      if (r.selectors.some((s) => s.trim() === sel)) r.walkDecls((d) => out.set(d.prop, d.value));
    });
    return out;
  };

  const tmRoute = declsOf(chatRoot, '.cv .um:not(.is-failed) .tm.tm-has-route');
  assert.equal(tmRoute.get('display'), 'grid');
  assert.equal(tmRoute.get('grid-template-columns'), 'auto minmax(0, 1fr)');
  assert.equal(tmRoute.get('min-width'), '0');
  assert.equal(tmRoute.get('max-width'), '100%');

  const rtClamp = declsOf(collabRoot, '.cv .rt .who-n');
  assert.equal(rtClamp.get('-webkit-line-clamp'), '2', '去向名称默认最多两行');
  assert.equal(rtClamp.get('white-space'), 'normal');
  const rtOpen = declsOf(collabRoot, '.cv .rt.is-open .who-n');
  assert.equal(rtOpen.get('-webkit-line-clamp'), 'unset', '点击展开后清除行数截断显示全称');
  const rtPhone = declsOf(collabRoot, '.cv.m .rt.rt-btn');
  assert.equal(rtPhone.get('min-height'), 'var(--hit)', '手机端去向点击区不少于 44px');
});

test('4. 正文阅读去蓝与行距统一：整数刻度中性等宽（桌面 13px / 手机 14px）、真链接下划线、对话与精读 14/24 桌面 15/25 手机 16/24 小标题', () => {
  const declsOf = (file, sel) => {
    const root = postcss.parse(readCv(file));
    const out = new Map();
    root.walkRules((r) => {
      if (r.selectors.some((s) => s.trim() === sel)) r.walkDecls((d) => out.set(d.prop, d.value));
    });
    return out;
  };

  // 行内代码去蓝且守住整数刻度（桌面 13px，手机 14px）
  const code = declsOf('conversation-c.css', '.cv .mdans :not(pre) > code');
  assert.equal(code.get('font-size'), '13px');
  assert.equal(code.get('color'), 'inherit');
  assert.equal(code.get('border'), '0');
  assert.equal(code.get('overflow-wrap'), 'break-word');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans :not(pre) > code').get('font-size'), '14px');
  assert.equal(declsOf('notes.css', '.cv.m .nr-read-article .mdans :not(pre) > code').get('font-size'), '14px');
  const proseVars = declsOf('conversation-c.css', '.cv .mdans .prose');
  assert.equal(proseVars.get('--tw-prose-code'), 'var(--t1)');
  assert.equal(proseVars.get('--tw-prose-invert-code'), 'var(--t1)');

  // 真链接深浅色统一保留蓝色并加下划线
  const link = declsOf('chat-v4.css', '.cv .mdans a');
  assert.equal(link.get('color'), 'var(--ui-brand-ink)');
  assert.equal(link.get('text-decoration'), 'underline');

  // 对话与精读桌面 14/24、小标题 16/24
  assert.equal(declsOf('conversation-c.css', '.cv .conv .mdans .prose').get('line-height'), '24px');
  assert.equal(declsOf('conversation-c.css', '.cv .conv .mdans h2').get('font-size'), '16px');
  assert.equal(declsOf('conversation-c.css', '.cv .conv .mdans h2').get('line-height'), '24px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans .prose').get('font-size'), '14px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans .prose').get('line-height'), '24px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans h2').get('font-size'), '16px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans h2').get('line-height'), '24px');

  // 手机 15/25、小标题 16/24、划词条 44x44
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans .prose').get('font-size'), '15px');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans .prose').get('line-height'), '25px');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans p').get('font-size'), '15px');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans li').get('font-size'), '15px');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans h2').get('font-size'), '16px');
  assert.equal(declsOf('notes.css', '.cv.m .nr-read-article .mdans .prose').get('font-size'), '15px');
  assert.equal(declsOf('notes.css', '.cv.m .nr-read-article .mdans .prose').get('line-height'), '25px');
  assert.equal(declsOf('conversation-c.css', '.cv.m .sel-bar-btn').get('min-height'), 'var(--hit)');
  assert.equal(declsOf('conversation-c.css', '.cv.m .sel-bar-btn').get('min-width'), 'var(--hit)');

  // 粗体保持字重 600 不叠亮色
  const strong = declsOf('conversation-c.css', '.cv .mdans strong');
  assert.equal(strong.get('font-weight'), '600');
  assert.equal(strong.get('color'), 'var(--t1)');
});

test('5. NoteBody 真实行为回归：弹层 [role=dialog] 与正文内 <a> 正常弹条、Esc 不回弹、邻格滚动不误关、触屏点击保护', () => {
  // 最小 DOM 节点树，支持 contains 与 closest
  class FakeNode {
    constructor(tag, attrs = {}, parent = null) {
      this.tag = tag.toLowerCase();
      this.attrs = attrs;
      this.parent = parent;
      this.children = [];
      this._listeners = new Map();
      if (parent) parent.children.push(this);
    }
    contains(other) {
      for (let n = other; n; n = n.parent) if (n === this) return true;
      return false;
    }
    matches(sel) {
      return sel.split(',').map((s) => s.trim()).some((part) => {
        if (part.startsWith('[')) {
          const m = /^\[([^=\]]+)(?:="([^"]*)")?\]$/u.exec(part);
          if (!m) return false;
          return m[2] === undefined ? Object.hasOwn(this.attrs, m[1]) : this.attrs[m[1]] === m[2];
        }
        return this.tag === part.toLowerCase();
      });
    }
    closest(sel) {
      for (let n = this; n; n = n.parent) if (n.matches(sel)) return n;
      return null;
    }
    addEventListener(type, fn) {
      const list = this._listeners.get(type) ?? [];
      list.push(fn);
      this._listeners.set(type, list);
    }
    removeEventListener(type, fn) {
      const list = this._listeners.get(type);
      if (!list) return;
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    }
    getBoundingClientRect() {
      return { left: 40, top: 80, right: 660, bottom: 820, width: 620, height: 740 };
    }
  }

  const prevWindow = globalThis.window;
  const prevDoc = globalThis.document;
  const prevNode = globalThis.Node;
  const prevRO = globalThis.ResizeObserver;

  const winListeners = [];
  const docListeners = [];
  let currentSel = null;
  const dispatch = (list, type, evt) => {
    for (const item of [...list]) {
      if (item.type === type) item.fn({ type, ...evt });
    }
  };

  try {
    globalThis.Node = FakeNode;
    globalThis.ResizeObserver = undefined;
    globalThis.window = {
      innerWidth: 700,
      innerHeight: 900,
      setTimeout,
      clearTimeout,
      requestAnimationFrame: (fn) => setTimeout(fn, 0),
      cancelAnimationFrame: (id) => clearTimeout(id),
      getSelection: () => currentSel,
      addEventListener: (type, fn, opt) => winListeners.push({ type, fn, capture: opt === true || Boolean(opt?.capture) }),
      removeEventListener: (type, fn) => {
        const idx = winListeners.findIndex((l) => l.type === type && l.fn === fn);
        if (idx >= 0) winListeners.splice(idx, 1);
      },
    };
    globalThis.document = {
      addEventListener: (type, fn, opt) => docListeners.push({ type, fn, capture: opt === true || Boolean(opt?.capture) }),
      removeEventListener: (type, fn) => {
        const idx = docListeners.findIndex((l) => l.type === type && l.fn === fn);
        if (idx >= 0) docListeners.splice(idx, 1);
      },
    };

    // 最小 Hook 运行时（真实挂载 NoteBody 与 SelectionToolbar）
    const st = { slots: [], effects: [], dirty: false, i: 0 };
    const depsMoved = (a, b) => !a || !b || a.length !== b.length || a.some((v, idx) => !Object.is(v, b[idx]));
    const slotOf = () => [st, st.i++];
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
    const fakeReact = {
      Fragment: 'Fragment',
      createContext: (v) => ({ Provider: ({ children }) => children, _v: v }),
      useContext: (c) => c?._v,
      useState: (init) => {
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
    const jsx = (type, props, key) => ({ type, props, key });

    const selMod = loadTsxPure('SelectionToolbar.tsx', {
      react: { default: fakeReact, ...fakeReact },
      'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
      './noteModel': { clampSelectionCoords, isSelectionRectVisible },
      './noteExcerptCtx': { cleanNodeText: () => '', extractSelectionText: () => '', extractTurnContextFromElement: () => ({}) },
      './conversation-c.css': {},
    });
    const noteModelReal = {
      clampSelectionCoords,
      isSelectionRectVisible,
      buildAiEditPrompt: () => '',
      buildNoteQuoteMarkdown: (t) => t,
      buildSendTargetOptions: () => [],
      DEFAULT_FEISHU_LOGIN_CMD: '',
      extractMarkdownHeadings: () => [],
      isProjectNoteEnded: () => false,
      isSafariBrowser: () => false,
      NOTE_DOC_TITLE_MAX: 80,
      resolveDefaultNoteView: () => 'read',
      validateFeishuDocUrl: () => ({ ok: true, url: 'https://example.feishu.cn/docx/Doc123456' }),
    };
    const noteMod = loadTsxPure('NoteBody.tsx', {
      react: { default: fakeReact, ...fakeReact },
      'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
      'react-dom': { createPortal: (node) => node },
      '@tanstack/react-query': { useQueryClient: () => ({}) },
      sonner: { toast: Object.assign(() => {}, { error: () => {}, success: () => {}, message: () => {} }) },
      '@client/src/hooks/use-workbench': { useSnapshot: () => ({ data: { topics: [], projects: [] } }), useSettings: () => ({ data: undefined }) },
      '@client/src/lib/clipboard': { copyText: async () => true },
      './SelectionToolbar': selMod,
      './noteModel': noteModelReal,
      './noteStore': {
        bindFeishuNoteDoc: async () => ({ ok: true, message: '' }),
        clearStashedExcerpts: () => {},
        createFeishuNoteDoc: async () => ({ ok: true, message: '' }),
        discardLegacyNoteDraft: async () => {},
        dispatchNoteComposerInsert: () => {},
        fetchFeishuDocComments: async () => ({ ok: true, message: '' }),
        fetchFeishuDocView: async () => ({ ok: true, message: '' }),
        fetchNote: async () => ({ ok: true, message: '' }),
        migrateLegacyNoteDraft: async () => ({ ok: true, message: '' }),
        removeStashedExcerpt: () => {},
        retryStashedExcerpts: async () => ({ ok: true, message: '' }),
        setNoteScopeForTopic: () => {},
        setNoteViewMode: () => {},
        unbindFeishuNoteDoc: async () => ({ ok: true, message: '' }),
        useLegacyNoteDraft: () => null,
        useNoteEntry: () => ({
          loaded: true,
          loading: false,
          loadError: '',
          legacyMarkdown: '',
          meta: { feishu: { doc_token: 'Doc123456', doc_url: 'https://example.feishu.cn/docx/Doc123456', doc_title: '测试笔记' } },
          feishuReady: true,
          feishuHint: '',
          feishuBusy: false,
          feishuError: '',
          viewLoading: false,
          viewError: '',
          commentsLoading: false,
          commentsError: '',
        }),
        useNoteScopeForTopic: () => 'topic',
        useNoteTenantHost: () => null,
        useNoteViewMode: () => 'read',
        useStashedExcerpts: () => [],
      },
      './docCache': {
        getCachedNoteDoc: () => ({ view: { markdown: '# 标题\n正文与 [链接](/topics)', title: '测试笔记' }, comments: { unresolved: [], resolved: [] } }),
        useCachedNoteDoc: () => ({ view: { markdown: '# 标题\n正文与 [链接](/topics)', title: '测试笔记' }, comments: { unresolved: [], resolved: [] } }),
        setCachedNoteDocScroll: () => {},
        markNoteDocViewStale: () => {},
      },
      './PaneContext': { usePaneFocused: () => true },
      './popDismiss': { watchEscapeDismiss: () => () => {}, watchPopDismiss: () => () => {} },
      './useFloatingPop': { portalRoot: () => null },
      './scrollMotion': { scrollBehavior: () => 'auto' },
      './Md': { Md: () => null },
      './NoteFeishuMenu': { NoteFeishuMenu: () => null },
      './NoteCommentsOverlay': { NoteCommentsOverlay: () => null },
      './sendOp': { sendOp: async () => ({ phase: 'done' }) },
      './launch': { onDevice: () => {} },
      './launchRepos': { launchPayload: () => ({}) },
      './notes.css': {},
    });

    // 构造位于 Drawer [role="dialog"] 内的 DOM 树 + 邻格 .feed
    const dialogRoot = new FakeNode('div', { role: 'dialog', class: 'm-sheet note-msheet' });
    const readRoot = new FakeNode('div', { class: 'nr-read-scroll' }, dialogRoot);
    const para = new FakeNode('p', {}, readRoot);
    const linkInside = new FakeNode('a', { href: '/topics' }, para);
    const tocBtn = new FakeNode('button', { 'data-testid': 'note-toc-toggle' }, dialogRoot);
    const selBarEl = new FakeNode('div', { 'data-testid': 'note-read-selbar' }, dialogRoot);
    const selBarBtn = new FakeNode('button', {}, selBarEl);
    const siblingFeed = new FakeNode('div', { class: 'feed' });

    const walk = function* (node) {
      if (!node || typeof node !== 'object') return;
      if (Array.isArray(node)) {
        for (const c of node) yield* walk(c);
        return;
      }
      yield node;
      yield* walk(node.props?.children);
    };
    let tree = null;
    const render = () => {
      for (let i = 0; i < 10; i += 1) {
        st.i = 0;
        st.dirty = false;
        tree = noteMod.NoteBody({ topicKey: 't1', mobile: true });
        for (const n of walk(tree)) {
          if (n.props?.className === 'nr-read-scroll' && n.props.ref) n.props.ref.current = readRoot;
        }
        st.effects.splice(0).forEach((run) => run());
        if (!st.dirty) return;
      }
    };
    const hasSelBar = () => [...walk(tree)].some((n) => n.type === selMod.SelectionToolbar && n.props?.testId === 'note-read-selbar');

    render();
    assert.equal(hasSelBar(), false, '初始无选区时不显示划词条');

    currentSel = {
      isCollapsed: false,
      rangeCount: 1,
      toString: () => '弹层里选中的文字',
      getRangeAt: () => ({
        commonAncestorContainer: para,
        getBoundingClientRect: () => ({ left: 80, top: 240, right: 260, bottom: 264, width: 180, height: 24 }),
      }),
    };

    // 场景 A：位于 [role="dialog"] 弹层内的正文 <p> 松手必须弹出划词条
    dispatch(docListeners, 'mouseup', { target: para });
    render();
    assert.equal(hasSelBar(), true, '位于 [role="dialog"] 弹层内的笔记正文划词松手必须弹出划词条');

    // 场景 E：分屏另一侧 .feed 自动滚底，不得把精读划词条收掉
    dispatch(winListeners, 'scroll', { target: siblingFeed });
    render();
    assert.equal(hasSelBar(), true, '分屏另一侧对话流滚动不得收起精读划词条');

    // 场景 F：iOS 轻点划词条按钮期间发生 selectionchange 折叠，不得在 click 前卸载划词条
    dispatch(docListeners, 'pointerdown', { target: selBarBtn });
    const savedSel = currentSel;
    currentSel = { isCollapsed: true, rangeCount: 0, toString: () => '' };
    dispatch(docListeners, 'selectionchange', {});
    render();
    assert.equal(hasSelBar(), true, '点击划词条期间 selectionchange 折叠不得抢先卸载按钮');
    currentSel = savedSel;

    // 场景 D：按 Esc keydown 收起，紧跟 Escape keyup 绝不能又弹回
    dispatch(docListeners, 'keydown', { key: 'Escape', target: para });
    render();
    assert.equal(hasSelBar(), false, '按 Escape keydown 后划词条必须隐藏');
    dispatch(docListeners, 'keyup', { key: 'Escape', target: para });
    render();
    assert.equal(hasSelBar(), false, 'Escape keyup 后划词条绝不能再次弹回');

    // 场景 B：划词拖到正文内 <a> 链接上松手，必须弹出划词条
    dispatch(docListeners, 'mouseup', { target: linkInside });
    render();
    assert.equal(hasSelBar(), true, '划词拖到精读正文内 <a> 链接上松手必须正常弹出划词条');

    // 场景 C：点目录切换按钮抬手，不得把旧选区重新顶出来盖住目录
    dispatch(docListeners, 'pointerdown', { target: tocBtn });
    dispatch(docListeners, 'mouseup', { target: tocBtn });
    render();
    assert.equal(hasSelBar(), false, '点目录按钮抬手不得把旧选区划词条重新顶出');

    // 阅读容器自身滚动必须先隐藏划词条
    dispatch(docListeners, 'mouseup', { target: para });
    render();
    assert.equal(hasSelBar(), true);
    dispatch(winListeners, 'scroll', { target: readRoot });
    render();
    assert.equal(hasSelBar(), false, '精读容器自身滚动时必须立即隐藏划词条');

    // 清理 effect
    for (const slot of st.slots) slot?.cleanup?.();
  } finally {
    globalThis.window = prevWindow;
    globalThis.document = prevDoc;
    globalThis.Node = prevNode;
    globalThis.ResizeObserver = prevRO;
  }
});
