// 笔记按 Esc 分层规矩、文档签作用域锁定、iframe 沙箱与空态/绑定态交互真实组件行为测试：
// 1. 桌面停靠态 GlobalNoteRail 与手机 NoteSheet 按 Esc 绝不关闭；
// 2. 浮层态 GlobalNoteRail 按 Esc 关闭阻断事件到双击 Esc 停止监听，650ms 内连按两次 Esc 不停任务不撤回原话（含真实 isRecallDomBlocked + advanceDoubleEsc）；
// 3. GlobalNoteRail / NoteCommentsOverlay / NoteFeishuMenu / NoteBody(目录、AI 改写) / 外部 watchPopDismiss 共享 popDismiss LIFO 栈，一次 Esc 只收最上层，不连带全关也不吞后开浮层；
// 4. DocTabPage 向 NoteBody 传 fixedScope={route.scope}，不受全局 scopeByTopic 误切，且 GlobalNoteRail 跟随文档格同样锁作用域；
// 5. NoteBody 校验飞书链接后才渲染带 sandbox/referrerPolicy/按源剪贴板权限的 iframe，非白名单链接拦截不画 iframe；
// 6. 空态展示「本机未同步草稿」（复制/一键迁入/丢弃）、绑定态展示「N 条暂存未带入」（重试/丢弃）以及 NoteFeishuMenu 两个 .nf-tab 带 .short。
// 跑：npm run test:note-esc
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import ts from 'typescript';

const CV = new URL('../client/src/cv/', import.meta.url);
const COMPONENTS = {
  [new URL('GlobalNoteRail.tsx', CV).href]: 'GlobalNoteRail.tsx',
  [new URL('NoteSheet.tsx', CV).href]: 'NoteSheet.tsx',
  [new URL('NoteBody.tsx', CV).href]: 'NoteBody.tsx',
  [new URL('SelectionToolbar.tsx', CV).href]: 'SelectionToolbar.tsx',
  [new URL('NoteFeishuMenu.tsx', CV).href]: 'NoteFeishuMenu.tsx',
  [new URL('NoteCommentsOverlay.tsx', CV).href]: 'NoteCommentsOverlay.tsx',
  [new URL('DocTabPage.tsx', CV).href]: 'DocTabPage.tsx',
  [new URL('m/Sheet.tsx', CV).href]: 'm/Sheet.tsx',
};

// ---- 最小 Hook 运行时 ----
const hooks = { current: null };
let idSeq = 0;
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
  createContext: (v) => ({ Provider: 'Provider', _v: v }),
  useContext: (c) => c?._v,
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
  useId: () => useMemo(() => `:r${(idSeq += 1)}:`, []),
  useEffect,
  useLayoutEffect: useEffect,
};

const mounted = new Set();
// onRender：每画一遍（含 effect 改状态后的重画）都回调一次，用来抓“首帧”画了什么
function mount(Component, props, { onRender } = {}) {
  const state = { slots: [], effects: [], dirty: false, i: 0 };
  let curProps = props;
  let tree = null;
  const commit = () => {
    for (let n = 0; n < 20; n += 1) {
      hooks.current = state;
      state.i = 0;
      state.dirty = false;
      tree = Component(curProps);
      hooks.current = null;
      onRender?.(tree);
      state.effects.splice(0).forEach((run) => run());
      if (!state.dirty) return;
    }
    throw new Error(`${Component.name} 停不下来，一直在重渲染`);
  };
  const m = {
    get tree() {
      return tree;
    },
    flush() {
      if (state.dirty) commit();
    },
    rerender(nextProps) {
      if (nextProps !== undefined) curProps = nextProps;
      commit();
    },
    unmount() {
      for (const slot of state.slots) slot?.cleanup?.();
      mounted.delete(m);
    },
  };
  mounted.add(m);
  commit();
  return m;
}
const flushAll = () => {
  for (const m of [...mounted]) m.flush();
};

function* walk(node) {
  if (node === null || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) yield* walk(child);
    return;
  }
  yield node;
  yield* walk(node.props?.children);
}
const byTestId = (m, id) => [...walk(m.tree)].find((n) => n.props?.['data-testid'] === id);
const allByTestId = (m, id) => [...walk(m.tree)].filter((n) => n.props?.['data-testid'] === id);
const textOf = (node) => {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (typeof node === 'object') return textOf(node.props?.children);
  return '';
};
const mountChild = (m, Component) => {
  const el = [...walk(m.tree)].find((n) => n.type === Component);
  assert.ok(el, `${m.tree?.type?.name ?? '父组件'} 里没画出 ${Component.name}`);
  return mount(Component, el.props);
};
const clickTrigger = (m, id) => {
  const btn = byTestId(m, id);
  assert.ok(btn, `没画出 ${id}`);
  if (btn.props.ref) btn.props.ref.current = { getBoundingClientRect: () => ({ top: 120, left: 900, right: 980, bottom: 150, width: 80, height: 30 }), contains: () => false };
  btn.props.onClick();
  flushAll();
};

// ---- 假 window / document：遵循 DOM 事件阶段顺序（window capture → document capture → document bubble → window bubble） ----
const listeners = { window: [], document: [] };
const capOf = (opt) => opt === true || Boolean(opt?.capture);
const target = (where) => ({
  addEventListener(type, fn, opt) {
    listeners[where].push({ type, fn, capture: capOf(opt) });
  },
  removeEventListener(type, fn, opt) {
    const at = listeners[where].findIndex((l) => l.type === type && l.fn === fn && l.capture === capOf(opt));
    if (at >= 0) listeners[where].splice(at, 1);
  },
});
globalThis.Element = class Element {
  constructor(matchesFn = null) {
    this._matches = matchesFn;
  }
  closest(sel) {
    return this._matches?.(sel) ? this : null;
  }
};
globalThis.HTMLElement = class HTMLElement extends globalThis.Element {};
const body = new globalThis.HTMLElement();
globalThis.window = {
  ...target('window'),
  innerWidth: 1440,
  innerHeight: 900,
  setTimeout,
  clearTimeout,
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  cancelAnimationFrame: (id) => clearTimeout(id),
  matchMedia: () => ({ matches: false }),
  getSelection: () => null,
  getComputedStyle: () => ({ overflowY: 'visible' }),
};
globalThis.document = {
  ...target('document'),
  body,
  activeElement: body,
  querySelector: (sel) => globalThis.__escTestEnv.querySelector?.(sel) ?? null,
};

function press(key, extra = {}) {
  const e = {
    type: 'keydown',
    key,
    target: body,
    isComposing: false,
    keyCode: 0,
    repeat: false,
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    shiftKey: false,
    defaultPrevented: false,
    stopped: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {
      this.stopped = true;
    },
    stopImmediatePropagation() {
      this.stopped = true;
    },
    ...extra,
  };
  for (const [where, capture] of [['window', true], ['document', true], ['document', false], ['window', false]]) {
    for (const l of [...listeners[where]]) {
      if (l.type === 'keydown' && l.capture === capture) l.fn(e);
    }
    if (e.stopped) break;
  }
  flushAll();
  return e;
}

// ---- 可控运行时测试状态 ----
const TOPIC = { key: 't-demo', number: 12, title: '示例话题', project_key: 'p-demo' };
const PROJECT = { key: 'p-demo', title: '示例专项', status: 'active' };
const makeBoundEntry = (docUrl = 'https://example.feishu.cn/docx/DocEsc123456') => ({
  loaded: true,
  loading: false,
  loadError: '',
  legacyMarkdown: '',
  meta: {
    rev: 'abcd1234',
    updated_at: 100,
    item_count: 1,
    unsent_count: 0,
    feishu: {
      doc_token: 'DocEsc123456',
      doc_url: docUrl,
      doc_type: 'docx',
      doc_title: '示例飞书笔记',
    },
  },
  feishuReady: true,
  feishuHint: '',
  feishuBusy: false,
  feishuError: '',
  viewLoading: false,
  viewError: '',
  commentsLoading: false,
  commentsError: '',
});
const makeUnboundEntry = () => ({
  loaded: true,
  loading: false,
  loadError: '',
  legacyMarkdown: '',
  meta: null,
  feishuReady: true,
  feishuHint: '',
  feishuBusy: false,
  feishuError: '',
  viewLoading: false,
  viewError: '',
  commentsLoading: false,
  commentsError: '',
});

const resetEnv = () => ({
  viewportWidth: 1440,
  visiblePanes: 2,
  railOpen: true,
  railClosedCalls: 0,
  paneFocused: true,
  paneTarget: { kind: 'topic', key: 't-demo' },
  path: '/docs/note/topic/t-demo',
  scopeByTopic: {},
  viewMode: 'read',
  entry: makeBoundEntry(),
  tenantHost: null,
  stashed: [],
  legacyDraft: null,
  copied: [],
  retryCalls: [],
  discardStashCalls: [],
  clearStashCalls: 0,
  migrateDraftCalls: 0,
  discardDraftCalls: 0,
  querySelector: null,
});
globalThis.__escTestEnv = resetEnv();

const lucideNames = (file) => /import\s*\{([^}]*)\}\s*from\s*'lucide-react'/u.exec(readFileSync(new URL(file, CV), 'utf8'))?.[1]
  .split(',')
  .map((name) => name.trim().split(/\s+as\s+/u)[0])
  .filter(Boolean) ?? [];
const lucide = [...new Set(Object.values(COMPONENTS).flatMap(lucideNames))];
const noop = 'export const NAME = () => {};';

const STUBS = {
  react: 'const R = globalThis.__fakeReact; export default R; export const { createContext, useContext, useState, useMemo, useCallback, useRef, useId, useEffect, useLayoutEffect } = R;',
  'react/jsx-runtime': 'export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx; export const Fragment = "Fragment";',
  'react-dom': 'export const createPortal = (node) => node;',
  'react-router-dom': 'export const useLocation = () => ({ pathname: "/topics/t-demo", search: "", hash: "" }); export const useNavigate = () => () => {}; export const Link = () => null; export const Navigate = () => null;',
  'lucide-react': lucide.map((name) => `export const ${name} = () => null;`).join('\n'),
  '@/components/ui/tabs': 'export const Segmented = ({ items, value, onValueChange }) => ({ type: "div", props: { role: "tablist", children: items.map((it) => ({ type: "button", props: { "data-val": it.value, "aria-selected": it.value === value, onClick: () => onValueChange(it.value), children: it.label } })) } });',
  '@/components/ui/button': 'export const IconButton = ({ children, ...rest }) => ({ type: "button", props: { ...rest, children } });',
  '@/components/ui/portal': 'export const cvContainer = () => null; export const RouteCloseGuard = () => null; export const usePaneClose = ({ onOpenChange }) => ({ onOpenChange, actionsRef: { current: null } });',
  '@/components/ui/ui.css': 'export {};',
  '@base-ui/react/drawer': [
    'const R = globalThis.__fakeReact;',
    'const Root = ({ open, onOpenChange, children }) => {',
    '  R.useEffect(() => {',
    '    if (!open) return undefined;',
    '    const onKey = (e) => {',
    '      if (e.key !== "Escape" || e.defaultPrevented) return;',
    '      let cancelled = false;',
    '      onOpenChange?.(false, { reason: "escape-key", cancel: () => { cancelled = true; } });',
    '      if (!cancelled) { e.preventDefault(); e.stopPropagation(); }',
    '    };',
    '    document.addEventListener("keydown", onKey);',
    '    return () => document.removeEventListener("keydown", onKey);',
    '  }, [open, onOpenChange]);',
    '  return open ? children : null;',
    '};',
    'const pass = ({ children, ...props }) => ({ type: "div", props: { ...props, children } });',
    'const Backdrop = ({ className }) => ({ type: "div", props: { className, onClick: () => globalThis.__escSheetBackdropClose?.() } });',
    'const RootWrap = (props) => {',
    '  globalThis.__escSheetBackdropClose = () => props.onOpenChange?.(false, { reason: "outside-press", cancel: () => {} });',
    '  return Root(props);',
    '};',
    'export const Drawer = { Root: RootWrap, Portal: pass, Backdrop, Viewport: pass, Popup: pass, Title: pass, Content: pass };',
  ].join('\n'),
  './TopicOverview': 'export const ProgressRail = () => null;',
  './RoleAvatar': 'export const TopicBadge = () => null;',
  './topicSelectors': 'export const selectTopicView = () => ({ tone: "idle", label: "", sub: "" });',
  '@tanstack/react-query': 'export const useQueryClient = () => ({});',
  sonner: 'const note = () => {}; export const toast = Object.assign(note, { error: note, success: note, message: note });',
  '@client/src/hooks/use-workbench': `export const newOpId = () => "op"; export const useSnapshot = () => ({ data: { topics: [${JSON.stringify(TOPIC)}], projects: [${JSON.stringify(PROJECT)}] } }); export const useSettings = () => ({ data: undefined }); export const useWebContract = () => 82; export const useWebOps = () => ["note_op"];`,
  '@client/src/hooks/use-breakpoint': 'export const useIsDesktop = () => true;',
  '@client/src/lib/clipboard': 'export const copyText = async (txt) => { globalThis.__escTestEnv.copied.push(txt); return true; };',
  './launch': noop.replace('NAME', 'onDevice'),
  './launchRepos': noop.replace('NAME', 'launchPayload'),
  './sendOp': 'export const sendOp = async () => ({ phase: "done" });',
  './format': 'export const shortTime = () => "";',
  './useFloatingPop': 'export const portalRoot = () => null;',
  './scrollMotion': 'export const scrollBehavior = () => "auto";',
  './Md': 'export const Md = () => null;',
  './noteExcerptCtx': 'export const NoteExcerptCtx = { Provider: ({ children }) => children }; export const cleanNodeText = () => ""; export const extractSelectionText = () => ""; export const extractTurnContextFromElement = () => ({});',
  './groups': 'export const isLeftGroup = () => false; export const topicAllows = () => true;',
  './store': 'export const useCollapsed = () => false;',
  './Shell': 'export const Head = () => null;',
  './ArtifactDocView': 'export const ArtifactDocView = () => null;',
  './PaneContext': [
    'export const PaneRedirect = () => null;',
    'export const usePaneFocused = () => globalThis.__escTestEnv.paneFocused;',
    'export const usePaneInSplit = () => false;',
    'export const usePaneLocation = () => ({ pathname: globalThis.__escTestEnv.path, search: "", hash: "" });',
    'export const usePaneNavigate = () => () => {};',
  ].join('\n'),
  './splitLayout': [
    'export const MIN_PANE_W = 360;',
    'export const MIN_SPLIT_VIEWPORT_W = 880;',
    'const panesOf = () => Array.from({ length: globalThis.__escTestEnv.visiblePanes }, (_, i) => ({ id: `g${i + 1}`, target: globalThis.__escTestEnv.paneTarget }));',
    'export const usePaneLayout = () => ({ version: 2, root: globalThis.__escTestEnv.visiblePanes > 1 ? { type: "split", id: "s1", dir: "row", ratio: 0.5 } : { type: "leaf", id: "g1" }, focusedGroupId: "g1", panes: panesOf() });',
    'export const rootSplitDirOf = (root) => (root.type === "split" ? root.dir : "row");',
    'export const useSplitViewport = () => ({ viewportWidth: globalThis.__escTestEnv.viewportWidth });',
    'export const visiblePanesOf = (s) => s.panes;',
    'export const focusedPaneOf = (s) => s.panes[0];',
    'export const parsePaneTarget = () => globalThis.__escTestEnv.paneTarget;',
    'export const openWorkTabPermanent = () => {};',
    'export const openTargetBeside = (t) => ({ panes: [{ id: "g2", target: t }], focusedGroupId: "g2" });',
    'export const openTargetInGroup = (t) => ({ state: { panes: [{ id: "g1", target: t }], focusedGroupId: "g1" } });',
    'export const paneTargetPath = () => "/docs/note/topic/t-demo";',
  ].join('\n'),
  './docCache': [
    'export const getCachedNoteDoc = () => ({ view: { markdown: "# 标题\\n正文", title: "示例飞书笔记" }, comments: { unresolved: [], resolved: [] } });',
    'export const useCachedNoteDoc = () => ({ view: { markdown: "# 标题\\n正文", title: "示例飞书笔记" }, comments: { unresolved: [], resolved: [] } });',
    'export const setCachedNoteDocScroll = () => {};',
    'export const markNoteDocViewStale = () => {};',
  ].join('\n'),
  './notes.css': 'export {};',
  './conversation-c.css': 'export {};',
  './CanvasDocView': 'export const CanvasDocView = () => null;',
  './gesture': ['beginSheetBodyDrag', 'hasActiveSelection', 'moveSheetBodyDrag', 'sheetDragClose', 'sheetDragOffset', 'sheetScrimOpacity']
    .map((name) => noop.replace('NAME', name)).join('\n'),
  '../avatarPicker': 'export const isDialogCoveredByHigherModal = () => false;',
  '../bgInert': 'export const useBackgroundInert = () => {};',
  './noteStore': [
    'export const useGlobalNoteRailState = () => ({ open: globalThis.__escTestEnv.railOpen, followMode: "auto", activeTarget: { scope: "topic", key: "t-demo", topicKey: "t-demo" }, widthPreset: "default", activeTab: "notes" });',
    'export const setGlobalRightRailTab = () => {};',
    'export const setGlobalNoteRailOpen = (open) => { globalThis.__escTestEnv.railOpen = open; if (!open) globalThis.__escTestEnv.railClosedCalls += 1; };',
    'export const setGlobalNoteTarget = () => {};',
    'export const toggleNoteFollowMode = () => "pinned";',
    'export const toggleNoteWidthPreset = () => "wide";',
    'export const useNoteEntry = () => globalThis.__escTestEnv.entry;',
    'export const useNoteScopeForTopic = (topicKey, hasProject) => (hasProject ? (globalThis.__escTestEnv.scopeByTopic[topicKey] ?? "topic") : "topic");',
    'export const setNoteScopeForTopic = (k, s) => { globalThis.__escTestEnv.scopeByTopic[k] = s; };',
    'export const useNoteViewMode = () => globalThis.__escTestEnv.viewMode;',
    'export const useNoteTenantHost = () => globalThis.__escTestEnv.tenantHost;',
    'export const useStashedExcerpts = () => globalThis.__escTestEnv.stashed;',
    'export const useLegacyNoteDraft = () => globalThis.__escTestEnv.legacyDraft;',
    'export const removeStashedExcerpt = (s, k, id) => { globalThis.__escTestEnv.discardStashCalls.push(id); };',
    'export const clearStashedExcerpts = () => { globalThis.__escTestEnv.clearStashCalls += 1; };',
    'export const retryStashedExcerpts = async (s, k, qc, opts) => { globalThis.__escTestEnv.retryCalls.push(opts ?? {}); return { ok: true, sent: 1, failed: 0, uncertain: 0, message: "已带入 1 条暂存摘录" }; };',
    'export const migrateLegacyNoteDraft = async () => { globalThis.__escTestEnv.migrateDraftCalls += 1; return { ok: true, message: "ok" }; };',
    'export const discardLegacyNoteDraft = async () => { globalThis.__escTestEnv.discardDraftCalls += 1; };',
    ...['setNoteViewMode', 'dispatchNoteComposerInsert'].map((name) => noop.replace('NAME', name)),
    ...['fetchNote', 'bindFeishuNoteDoc', 'createFeishuNoteDoc', 'unbindFeishuNoteDoc', 'fetchFeishuDocView', 'fetchFeishuDocComments']
      .map((name) => `export const ${name} = async () => ({ ok: true, message: "ok" });`),
  ].join('\n'),
};

const REAL = {
  './NoteBody': 'NoteBody.tsx',
  './SelectionToolbar': 'SelectionToolbar.tsx',
  './NoteFeishuMenu': 'NoteFeishuMenu.tsx',
  './NoteCommentsOverlay': 'NoteCommentsOverlay.tsx',
  './m/Sheet': 'm/Sheet.tsx',
  './noteModel': 'noteModel.ts',
  './docRoute': 'docRoute.ts',
  './popDismiss': 'popDismiss.ts',
};

registerHooks({
  resolve(specifier, context, next) {
    if (!Object.hasOwn(COMPONENTS, context.parentURL ?? '')) return next(specifier, context);
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    if (Object.hasOwn(REAL, specifier)) return { url: new URL(REAL[specifier], CV).href, shortCircuit: true };
    throw new Error(`${COMPONENTS[context.parentURL]} 多了依赖 ${specifier}：在 note-esc.test.mjs 的 STUBS 或 REAL 里给它一个去处`);
  },
  load(url, context, next) {
    if (!Object.hasOwn(COMPONENTS, url)) return next(url, context);
    const out = ts.transpileModule(readFileSync(new URL(url), 'utf8'), {
      fileName: COMPONENTS[url],
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    });
    return { format: 'module', source: out.outputText, shortCircuit: true };
  },
});

const { GlobalNoteRail } = await import(new URL('GlobalNoteRail.tsx', CV).href);
const { NoteSheet } = await import(new URL('NoteSheet.tsx', CV).href);
const { NoteBody } = await import(new URL('NoteBody.tsx', CV).href);
const { SelectionToolbar } = await import(new URL('SelectionToolbar.tsx', CV).href);
const { NoteFeishuMenu } = await import(new URL('NoteFeishuMenu.tsx', CV).href);
const { NoteCommentsOverlay } = await import(new URL('NoteCommentsOverlay.tsx', CV).href);
const DocTabPage = (await import(new URL('DocTabPage.tsx', CV).href)).default;
const { Sheet } = await import(new URL('m/Sheet.tsx', CV).href);
const { watchPopDismiss } = await import(new URL('popDismiss.ts', CV).href);
const { advanceDoubleEsc, isRecallDomBlocked } = await import(new URL('recallState.ts', CV).href);

afterEach(() => {
  for (const m of [...mounted]) m.unmount();
  globalThis.__escTestEnv = resetEnv();
  listeners.window.length = 0;
  assert.deepEqual(listeners.document.filter((l) => l.type === 'keydown'), [], '卸载后 document 上不该留着按键监听');
});

test('桌面停靠态 GlobalNoteRail（1440px 双开）按 Esc 不关；点关闭钮照旧关闭', () => {
  globalThis.__escTestEnv.viewportWidth = 1440;
  globalThis.__escTestEnv.visiblePanes = 2;
  const rail = mount(GlobalNoteRail, {});
  const aside = byTestId(rail, 'global-note-rail');
  assert.ok(aside, '全局宽笔记栏画出来了');
  assert.equal(aside.props['data-note-mode'], 'docked');

  press('Escape');
  press('Escape');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0, '停靠态按 Esc 笔记栏绝不关');

  const bodyComp = mountChild(rail, NoteBody);
  const closeBtn = byTestId(bodyComp, 'note-rail-close');
  assert.ok(closeBtn, '桌面笔记头部有关闭钮');
  closeBtn.props.onClick();
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 1, '点关闭钮收起全局笔记栏');
});

test('重要-1：浮层态 GlobalNoteRail 关闭时阻断事件并识别新选择器，650ms 内连按两次 Esc 不停任务不撤回原话', () => {
  globalThis.__escTestEnv.viewportWidth = 1240; // <1308px 双开 → overlay
  globalThis.__escTestEnv.visiblePanes = 2;

  // 模拟运行中任务先挂在 window 冒泡上的对话区双击 Esc 监听（使用真实 advanceDoubleEsc 与 isRecallDomBlocked）
  let lastAt = 0;
  let clock = 1000;
  const actions = [];
  let stopTriggered = 0;
  const onConvWindowKeyDown = (e) => {
    if (e.key !== 'Escape' || e.repeat || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.defaultPrevented) return;
    if (e.isComposing || e.keyCode === 229) return;
    const blocked = isRecallDomBlocked(null, e.target);
    const res = advanceDoubleEsc(lastAt, clock, { paneFocused: true, active: true, blocked });
    lastAt = res.nextLastAt;
    actions.push(res.action);
    if (res.action === 'trigger') stopTriggered += 1;
  };
  window.addEventListener('keydown', onConvWindowKeyDown);

  // 之后打开工作区浮层态笔记栏
  const rail = mount(GlobalNoteRail, {});
  assert.equal(byTestId(rail, 'global-note-rail').props['data-note-mode'], 'overlay');

  // 真实 isRecallDomBlocked 须识别新 global-note-rail 浮层及笔记栏内焦点
  globalThis.__escTestEnv.querySelector = (sel) => (sel.includes('[data-testid="global-note-rail"][data-note-mode="overlay"]') ? {} : null);
  assert.equal(isRecallDomBlocked(null, body), true, '浮层态 global-note-rail 在场时必须拦截双击停止');
  globalThis.__escTestEnv.querySelector = null;
  const insideRail = new globalThis.HTMLElement((sel) => sel.includes('[data-testid="global-note-rail"]'));
  assert.equal(isRecallDomBlocked(null, insideRail), true, '焦点在 global-note-rail 内必须拦截双击停止');

  // 第一次按 Esc（t=1000ms）：在 document 冒泡层关闭浮层笔记栏，阻断传递到 window，不给双击停止上膛
  const e1 = press('Escape');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 1, '第一下 Esc 关闭浮层笔记栏');
  assert.equal(e1.defaultPrevented, true);
  assert.equal(e1.stopped, true);
  assert.deepEqual(actions, [], '关栏那一下绝不能到达对话区双击停止监听');

  // 笔记栏随 open=false 卸载
  rail.rerender();

  // 200ms 后（仍在 650ms 窗口内）再按一次 Esc：最多进入第一次 arm，绝不触发 trigger 停任务/撤回原话
  clock = 1200;
  press('Escape');
  assert.deepEqual(actions, ['arm'], '关栏后 650ms 内再按一次 Esc 仅记为首下 arm，不触发 trigger');
  assert.equal(stopTriggered, 0, '绝不得误停任务或撤回原话');

  window.removeEventListener('keydown', onConvWindowKeyDown);
});

test('重要-2：多弹层经 popDismiss 共享 LIFO 栈逐层收起（评论叠层 + 飞书面板 + 外部菜单 + 目录 + 浮层笔记栏）', () => {
  // 场景 A：浮层笔记栏开着 + 外部 watchPopDismiss 菜单开着 -> 第一下只收外部菜单，第二下才收浮层笔记栏
  globalThis.__escTestEnv.viewportWidth = 1240;
  globalThis.__escTestEnv.visiblePanes = 2;
  const rail = mount(GlobalNoteRail, {});
  let menuClosed = 0;
  const offMenu = watchPopDismiss({
    triggerRef: { current: null },
    popRef: { current: null },
    paneFocused: true,
    onClose: () => {
      menuClosed += 1;
      offMenu();
    },
  });
  const eA1 = press('Escape');
  assert.equal(eA1.defaultPrevented, true);
  assert.equal(menuClosed, 1, '第一下 Esc 先关后开的外部浮层菜单');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0, '不得连带关掉底层浮层笔记栏');
  press('Escape');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 1, '第二下 Esc 再关浮层笔记栏');
  rail.unmount();

  // 场景 B：停靠态评论叠层开着 + 飞书面板叠在上面 -> 第一下只收飞书面板，第二下再收评论叠层
  globalThis.__escTestEnv = resetEnv();
  globalThis.__escTestEnv.viewportWidth = 1440;
  const rail2 = mount(GlobalNoteRail, {});
  const bodyComp = mountChild(rail2, NoteBody);
  clickTrigger(bodyComp, 'note-comments-toggle');
  const cmt = mountChild(bodyComp, NoteCommentsOverlay);
  assert.ok(byTestId(cmt, 'note-comments-overlay'), '评论叠层已开');

  const feishu = mountChild(bodyComp, NoteFeishuMenu);
  clickTrigger(feishu, 'note-feishu-trigger');
  assert.ok(byTestId(feishu, 'note-feishu-panel'), '飞书面板叠在评论叠层之上');

  const eB1 = press('Escape');
  bodyComp.rerender();
  assert.equal(eB1.defaultPrevented, true);
  assert.equal(byTestId(feishu, 'note-feishu-panel'), undefined, '第一下 Esc 只收最上层的飞书面板');
  assert.equal([...walk(bodyComp.tree)].some((n) => n.type === NoteCommentsOverlay && n.props.open), true, '底下评论叠层保持打开');

  // 评论叠层仍开着时，再开一个外部 watchPopDismiss 菜单 -> Esc 必须先收后开的外部菜单，不能被底层评论叠层吞掉
  let extClosed = 0;
  const offExt = watchPopDismiss({
    triggerRef: { current: null },
    popRef: { current: null },
    paneFocused: true,
    onClose: () => {
      extClosed += 1;
      offExt();
    },
  });
  press('Escape');
  bodyComp.rerender();
  assert.equal(extClosed, 1, '后开的外部菜单优先收到 Esc');
  assert.equal([...walk(bodyComp.tree)].some((n) => n.type === NoteCommentsOverlay && n.props.open), true, '底层评论叠层不得抢先吞掉外部菜单的 Esc');

  // 再按一次 Esc -> 收掉评论叠层，停靠笔记栏照旧不关
  press('Escape');
  bodyComp.rerender();
  assert.equal([...walk(bodyComp.tree)].some((n) => n.type === NoteCommentsOverlay && n.props.open), false, '再按 Esc 收起评论叠层');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0);
  cmt.unmount();

  // 场景 C：精读目录弹层与「让 AI 改这段」弹层（NoteBody 内部弹层）均经 popDismiss 共享栈逐层收起，且尊重 defaultPrevented
  clickTrigger(bodyComp, 'note-toc-toggle');
  assert.ok(byTestId(bodyComp, 'note-toc-popover'), '目录弹层已开');
  press('Escape', { defaultPrevented: true });
  assert.ok(byTestId(bodyComp, 'note-toc-popover'), '已被内层 defaultPrevented 消费的 Esc 不得关目录');
  press('Escape');
  assert.equal(byTestId(bodyComp, 'note-toc-popover'), undefined, '正常 Esc 收起目录弹层');

  // 触发精读划词 -> 打开「让 AI 改这段」弹层 -> 再开外部浮层菜单 -> 先关外部菜单再关 AI 改写弹层
  const readBodyNode = byTestId(bodyComp, 'note-read-body');
  const fakeReadRoot = { contains: () => true, scrollTop: 0, getBoundingClientRect: () => ({ top: 120, left: 0, right: 800, bottom: 900, width: 800, height: 780 }) };
  readBodyNode.props.ref.current = fakeReadRoot;
  const prevGetSelection = window.getSelection;
  window.getSelection = () => ({
    isCollapsed: false,
    rangeCount: 1,
    getRangeAt: () => ({
      commonAncestorContainer: fakeReadRoot,
      getBoundingClientRect: () => ({ left: 100, width: 80, top: 200, bottom: 220, height: 20 }),
    }),
    toString: () => '需要精简的一段原文',
    removeAllRanges: () => {},
  });
  for (const l of [...listeners.document]) {
    if (l.type === 'mouseup') l.fn({});
  }
  flushAll();
  window.getSelection = prevGetSelection;
  const selBarComp = mountChild(bodyComp, SelectionToolbar);
  clickTrigger(selBarComp, 'note-read-ai-edit');
  selBarComp.unmount();
  flushAll();
  assert.ok(byTestId(bodyComp, 'note-ai-edit-dialog'), 'AI 改写弹层已开');

  let aiTopMenuClosed = 0;
  const offAiMenu = watchPopDismiss({
    triggerRef: { current: null },
    popRef: { current: null },
    paneFocused: true,
    onClose: () => {
      aiTopMenuClosed += 1;
      offAiMenu();
    },
  });
  press('Escape');
  assert.equal(aiTopMenuClosed, 1, '先收后开的外部菜单');
  assert.ok(byTestId(bodyComp, 'note-ai-edit-dialog'), 'AI 改写弹层不得抢先被关或吞掉外部菜单的 Esc');
  press('Escape');
  assert.equal(byTestId(bodyComp, 'note-ai-edit-dialog'), undefined, '第二下 Esc 收起 AI 改写弹层');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0);

  // 场景 D：非聚焦窗格的弹层不抢 Esc
  globalThis.__escTestEnv.paneFocused = false;
  clickTrigger(bodyComp, 'note-toc-toggle');
  assert.ok(byTestId(bodyComp, 'note-toc-popover'));
  const eUnfocused = press('Escape');
  assert.equal(eUnfocused.defaultPrevented, false, '非聚焦窗格不消费 Esc');
  assert.ok(byTestId(bodyComp, 'note-toc-popover'), '非聚焦窗格目录保持不动');
});

test('重要-3：DocTabPage 传 fixedScope={route.scope} 锁定文档签作用域，不随全局 scopeByTopic 串成专项总记', () => {
  // 先模拟用户在全局笔记栏把该话题切到过「专项总记」
  globalThis.__escTestEnv.scopeByTopic['t-demo'] = 'project';
  globalThis.__escTestEnv.path = '/docs/note/topic/t-demo';

  const topicDocPage = mount(DocTabPage, {});
  const topicBody = mountChild(topicDocPage, NoteBody);
  const nb = byTestId(topicBody, 'note-body');
  assert.equal(nb.props['data-note-scope'], 'topic', '话题文档签必须锁定 topic，不被 scopeByTopic 串成 project');
  assert.equal(byTestId(topicBody, 'note-scope-project'), undefined, '锁定作用域的独立文档签不得显示「本话题 | 专项总记」切换');
  assert.ok(byTestId(topicBody, 'note-head-topic-label'), '话题文档签标题区显示固定标题而非切换栏');
  topicDocPage.unmount();
  topicBody.unmount();

  // 专项总记文档签锁定 project
  globalThis.__escTestEnv.path = '/docs/note/project/p-demo';
  const projDocPage = mount(DocTabPage, {});
  const projBody = mountChild(projDocPage, NoteBody);
  assert.equal(byTestId(projBody, 'note-body').props['data-note-scope'], 'project');
  assert.equal(byTestId(projBody, 'note-scope-topic'), undefined);
  projDocPage.unmount();
  projBody.unmount();

  // GlobalNoteRail 跟随 doc:note/topic/t-demo 分屏格时同样锁定 topic
  globalThis.__escTestEnv.paneTarget = { kind: 'doc', key: 'note/topic/t-demo' };
  const rail = mount(GlobalNoteRail, {});
  const railBody = mountChild(rail, NoteBody);
  assert.equal(byTestId(railBody, 'note-body').props['data-note-scope'], 'topic', '笔记栏跟随话题文档格时也锁定 topic');
});

test('重要-4 组件行为：编辑视图 iframe 补齐 sandbox（无顶层导航）、referrerPolicy 与按源剪贴板权限，非法域名拦截不画 iframe', () => {
  globalThis.__escTestEnv.viewMode = 'edit';
  globalThis.__escTestEnv.entry = makeBoundEntry('https://example.feishu.cn/docx/DocEsc123456');

  const safeBody = mount(NoteBody, { topic: TOPIC, topicKey: TOPIC.key, project: PROJECT, projectKey: PROJECT.key });
  const iframe = byTestId(safeBody, 'note-feishu-iframe');
  assert.ok(iframe, '合法飞书链接渲染 iframe');
  assert.equal(iframe.props.src, 'https://example.feishu.cn/docx/DocEsc123456');
  assert.equal(
    iframe.props.sandbox,
    'allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads',
    'iframe 必须带最小必要 sandbox 且不给 allow-top-navigation',
  );
  assert.equal(iframe.props.sandbox.includes('allow-top-navigation'), false);
  assert.equal(iframe.props.referrerPolicy, 'no-referrer');
  assert.equal(
    iframe.props.allow,
    'clipboard-read https://example.feishu.cn; clipboard-write https://example.feishu.cn',
    '剪贴板权限必须按校验后的飞书源限制',
  );
  safeBody.unmount();

  // 篡改/非白名单域名不得渲染 iframe，展示拦截提示
  globalThis.__escTestEnv.entry = makeBoundEntry('https://evil.example/docx/DocEsc123456');
  const blockedBody = mount(NoteBody, { topic: TOPIC, topicKey: TOPIC.key, project: PROJECT, projectKey: PROJECT.key });
  assert.equal(byTestId(blockedBody, 'note-feishu-iframe'), undefined, '非白名单域名严禁渲染 iframe');
  assert.ok(byTestId(blockedBody, 'note-iframe-blocked'), '非白名单域名展示拦截提示');
});

test('重要-12/13 组件行为：空态「本机未同步草稿」交互、绑定态「N 条暂存未带入」重试丢弃与 .nf-tab.short', () => {
  // 1. 空态「本机未同步草稿」：展示复制、一键迁入、丢弃并触发对应动作
  globalThis.__escTestEnv.entry = makeUnboundEntry();
  globalThis.__escTestEnv.legacyDraft = {
    storageKey: 'covey.note.v2:tag:topic:t-demo',
    scope: 'topic',
    key: 't-demo',
    markdown: '# 未同步结论\n\n待迁入正文',
    updatedAt: 1000,
  };
  const emptyBody = mount(NoteBody, { topic: TOPIC, topicKey: TOPIC.key, project: PROJECT, projectKey: PROJECT.key });
  const draftCard = byTestId(emptyBody, 'note-legacy-draft');
  assert.ok(draftCard, '空态展示「本机未同步草稿」卡片');
  assert.match(textOf(draftCard), /本机未同步草稿/u);

  byTestId(emptyBody, 'note-legacy-draft-copy').props.onClick();
  assert.deepEqual(globalThis.__escTestEnv.copied, ['# 未同步结论\n\n待迁入正文']);
  byTestId(emptyBody, 'note-legacy-draft-migrate').props.onClick();
  assert.equal(globalThis.__escTestEnv.migrateDraftCalls, 1);
  byTestId(emptyBody, 'note-legacy-draft-discard').props.onClick();
  assert.equal(globalThis.__escTestEnv.discardDraftCalls, 1);

  // NoteFeishuMenu 未关联面板的两个 .nf-tab 都挂 .short 防窄宽折行
  const menu = mountChild(emptyBody, NoteFeishuMenu);
  clickTrigger(menu, 'note-feishu-trigger');
  const tabCreate = byTestId(menu, 'note-feishu-tab-create');
  const tabBind = byTestId(menu, 'note-feishu-tab-bind');
  assert.ok(tabCreate.props.className.split(/\s+/u).includes('short'), '创建飞书文档 tab 须挂 .short');
  assert.ok(tabBind.props.className.split(/\s+/u).includes('short'), '关联已有文档 tab 须挂 .short');
  menu.unmount();
  emptyBody.unmount();

  // 2. 已绑定态「N 条暂存未带入」：同时含 failed 与 uncertain，支持重试与丢弃，批量重试不重发待确认项
  globalThis.__escTestEnv = resetEnv();
  globalThis.__escTestEnv.entry = makeBoundEntry();
  globalThis.__escTestEnv.stashed = [
    { id: 'st-fail', excerpt: '> 失败那条', createdAt: 1, status: 'failed', lastError: '网络错误' },
    { id: 'st-uncertain', excerpt: '> 超时那条', createdAt: 2, status: 'uncertain', lastError: '等待超时' },
  ];
  const boundBody = mount(NoteBody, { topic: TOPIC, topicKey: TOPIC.key, project: PROJECT, projectKey: PROJECT.key });
  const stashBar = byTestId(boundBody, 'note-bound-stashed-bar');
  assert.ok(stashBar, '绑定后仍展示未带入暂存栏');
  assert.match(textOf(stashBar), /2 条暂存未带入/u);
  assert.match(textOf(stashBar), /含 1 条待确认/u);
  assert.equal(allByTestId(boundBody, 'note-bound-stash-item').length, 2);

  // 点击批量重试：不带 includeUncertain
  byTestId(boundBody, 'note-stash-retry-all').props.onClick();
  assert.deepEqual(globalThis.__escTestEnv.retryCalls[0], {}, '批量重试默认不重发待确认项');

  // 点击超时项的显式「仍要重试」：带 excerptId 与 includeUncertain: true
  byTestId(boundBody, 'note-stash-item-retry-uncertain').props.onClick();
  assert.deepEqual(globalThis.__escTestEnv.retryCalls[1], { excerptId: 'st-uncertain', includeUncertain: true });

  // 点击单条丢弃与全部丢弃
  allByTestId(boundBody, 'note-stash-item-discard')[0].props.onClick();
  assert.deepEqual(globalThis.__escTestEnv.discardStashCalls, ['st-fail']);
  byTestId(boundBody, 'note-stash-discard-all').props.onClick();
  assert.equal(globalThis.__escTestEnv.clearStashCalls, 1);
});

test('手机笔记抽屉按 Esc 不关；点遮罩照旧关；别处默认 Sheet 照旧按 Esc 关', () => {
  let closed = 0;
  const noteSheet = mount(NoteSheet, {
    open: true,
    topic: TOPIC,
    topicKey: TOPIC.key,
    topicTitle: TOPIC.title,
    onClose: () => { closed += 1; },
  });
  const sheet = mountChild(noteSheet, Sheet);
  const drawerEl = [...walk(sheet.tree)].find((n) => typeof n.type === 'function' && n.props?.onOpenChange);
  assert.ok(drawerEl, 'Sheet 应挂载 Base UI Drawer.Root 并传入 onOpenChange');
  const drawerRoot = mount(drawerEl.type, drawerEl.props);
  press('Escape');
  assert.equal(closed, 0, '按 Esc 手机笔记抽屉不关');

  const bodyComp = mountChild(sheet, NoteBody);
  assert.equal(byTestId(bodyComp, 'note-rail-close'), undefined, '手机不画桌面关闭钮');

  const scrim = [...walk(drawerRoot.tree)].find((n) => typeof n.props?.className === 'string' && n.props.className.split(' ').includes('m-scrim'));
  assert.ok(scrim, '抽屉后面有遮罩');
  const scrimRendered = typeof scrim.type === 'function' ? scrim.type(scrim.props) : scrim;
  scrimRendered.props.onClick();
  assert.equal(closed, 1, '点遮罩关上笔记抽屉');

  for (const m of [...mounted]) m.unmount();

  let defaultSheetClosed = 0;
  const defSheet = mount(Sheet, { open: true, onClose: () => { defaultSheetClosed += 1; }, title: '换配置', children: null });
  const defDrawer = [...walk(defSheet.tree)].find((n) => typeof n.type === 'function' && n.props?.onOpenChange);
  assert.ok(defDrawer, '默认 Sheet 应挂载 Base UI Drawer.Root');
  mount(defDrawer.type, defDrawer.props);
  const e = press('Escape');
  assert.equal(defaultSheetClosed, 1, '默认 Sheet 按 Esc 关上');
  assert.equal(e.stopped, true, '默认 Sheet 阻断 Esc 冒泡');
});

test('飞书内嵌编辑慢载提示条：onLoad 到了自动收起；正文已画出但 onLoad 迟迟不来时能手动关掉', () => {
  globalThis.__escTestEnv.viewMode = 'edit';
  globalThis.__escTestEnv.entry = makeBoundEntry();
  const slowTimers = [];
  const realSetTimeout = window.setTimeout;
  window.setTimeout = (fn, ms) => (ms === 6000 ? slowTimers.push(fn) : realSetTimeout(fn, ms));
  const fireSlow = () => {
    slowTimers.splice(0).forEach((fn) => fn());
    flushAll();
  };
  const props = { topic: TOPIC, topicKey: TOPIC.key, project: PROJECT, projectKey: PROJECT.key };
  try {
    const loaded = mount(NoteBody, props);
    assert.equal(byTestId(loaded, 'note-iframe-fallback'), undefined, '没到慢载阈值不弹提示条');
    fireSlow();
    assert.ok(byTestId(loaded, 'note-iframe-fallback'), '超过慢载阈值弹出提示条');
    byTestId(loaded, 'note-feishu-iframe').props.onLoad();
    flushAll();
    assert.equal(byTestId(loaded, 'note-iframe-fallback'), undefined, 'iframe onLoad 到了提示条自动收起');
    loaded.unmount();

    const stuck = mount(NoteBody, props);
    fireSlow();
    const close = byTestId(stuck, 'note-iframe-fallback-close');
    assert.ok(close, '提示条带关闭钮');
    assert.equal(close.props['aria-label'], '关闭提示');
    close.props.onClick();
    flushAll();
    assert.equal(byTestId(stuck, 'note-iframe-fallback'), undefined, '点关闭后提示条收起，不再占着正文上方');
    assert.ok(byTestId(stuck, 'note-feishu-iframe'), '关提示条不影响内嵌文档');
    fireSlow();
    assert.equal(byTestId(stuck, 'note-iframe-fallback'), undefined, '同一篇文档关过就不再弹');
  } finally {
    window.setTimeout = realSetTimeout;
  }
});

test('从话题切到未绑定的活跃专项：创建飞书文档的标题框第一帧就是专项默认标题，不闪上一话题的标题', () => {
  globalThis.__escTestEnv.entry = makeUnboundEntry();
  const TOPIC_TITLE = 'T12 示例话题 · 精读笔记';
  const PROJECT_TITLE = '专项「示例专项」· 精读总记';
  const valueOf = (tree, id) => [...walk(tree)].find((n) => n.props?.['data-testid'] === id)?.props.value;

  const frames = [];
  const topicProps = { topic: TOPIC, topicKey: TOPIC.key, project: PROJECT, projectKey: PROJECT.key };
  const projectProps = { project: PROJECT, projectKey: PROJECT.key, fixedScope: 'project' };
  const nb = mount(NoteBody, topicProps, { onRender: (tree) => frames.push(valueOf(tree, 'note-empty-title-input')) });
  assert.equal(valueOf(nb.tree, 'note-empty-title-input'), TOPIC_TITLE);

  byTestId(nb, 'note-empty-title-input').props.onChange({ target: { value: '我改过的话题标题' } });
  flushAll();
  assert.equal(valueOf(nb.tree, 'note-empty-title-input'), '我改过的话题标题');

  frames.length = 0;
  nb.rerender(projectProps);
  assert.ok(frames.length > 0);
  assert.deepEqual([...new Set(frames)], [PROJECT_TITLE], '切到专项后每一帧（含第一帧）都是专项默认标题');

  // 飞书菜单里的「创建飞书文档」标题框同理
  const menuFrames = [];
  const menuProps = (scope, targetKey, defaultTitle) => ({ scope, targetKey, entry: makeUnboundEntry(), defaultTitle });
  const menu = mount(NoteFeishuMenu, menuProps('topic', TOPIC.key, TOPIC_TITLE), { onRender: (tree) => menuFrames.push(valueOf(tree, 'note-feishu-title-input')) });
  clickTrigger(menu, 'note-feishu-trigger');
  assert.equal(valueOf(menu.tree, 'note-feishu-title-input'), TOPIC_TITLE);
  menuFrames.length = 0;
  menu.rerender(menuProps('project', PROJECT.key, PROJECT_TITLE));
  assert.deepEqual([...new Set(menuFrames)], [PROJECT_TITLE], '飞书菜单切到专项后第一帧就是专项默认标题');
});
