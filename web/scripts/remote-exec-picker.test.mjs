// 远端执行位置按 exec_node 聚合 + 远端工作目录选择器（T368）
import * as workspaceView from '../client/src/cv/workspaceView.ts';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';

const require = createRequire(import.meta.url);
const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');

function transpileCjs(relPath) {
  const ts = require('typescript');
  const full = path.join(ROOT, relPath);
  const src = fs.readFileSync(full, 'utf8');
  return ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
}

function loadLaunchModule() {
  const js = transpileCjs('client/src/cv/launch.ts');
  const mod = { exports: {} };
  const stub = {
    react: { useEffect: () => {}, useRef: (v) => ({ current: v }), useState: (v) => [v, () => {}], useSyncExternalStore: (_c, s) => s() },
    'react-router-dom': { useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    '@client/src/api/peer': {
      disambiguatePeers: (x) => x,
      displayWorkspaceForNode: (w) => w,
      LOCAL_NODE_LABEL: '主节点',
      LOCAL_NODE_PICKER_LABEL: '主节点（本机）',
      mergeLaunchWorkspacesMulti: () => [],
      nodeSyncStatus: () => ({ online: true, state: 'online', label: '在线', detail: '' }),
      normalizePeerLaunchData: (x) => x,
      peerForWorkspace: () => null,
      peerLastSync: () => undefined,
      peerUrlForTopic: () => undefined,
      rawPeerWorkspace: (w) => w,
    },
    '@client/src/hooks/use-workbench': {
      newOpId: () => 'op-1',
      SNAPSHOT_KEY: ['snap'],
      useAllPeerSettings: () => ({ data: {} }),
      usePeers: () => [],
      useSettings: () => ({ data: undefined }),
      useSnapshot: () => ({ data: undefined }),
    },
    './lib': { pref: (_k, d) => d, setPref: () => {} },
    './opWords': { opWords: (p, m) => m || p },
    './sendOp': { sendOp: async () => ({ phase: 'done' }) },
  };
  new Function('exports', 'require', js)(mod.exports, (k) => stub[k] ?? {});
  return mod.exports;
}

const CustomSelectSym = Symbol('CustomSelect');
const FragmentSym = Symbol('Fragment');

function loadLaunchPanel(launchMod) {
  const js = transpileCjs('client/src/cv/LaunchPanel.tsx');
  const mod = { exports: {} };
  const jsx = (type, props) => ({ type, props: props || {} });
  const stub = {
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: FragmentSym },
    react: {
      default: {},
      useMemo: (fn) => fn(),
      useState: (v) => [v, () => {}],
    },
    'lucide-react': { Activity: 'i', ChevronDown: 'i', ChevronUp: 'i', Loader2: 'i', Server: 'i' },
    '@tanstack/react-query': { useQueryClient: () => ({ invalidateQueries: () => {} }) },
    sonner: { toast: { success: () => {}, error: () => {} } },
    '@client/src/api/peer': { displayWorkspaceForNode: (w) => w },
    '@client/src/hooks/use-workbench': {
      newOpId: () => 'op-1',
      PEER_SETTINGS_KEY: ['peer-settings'],
      SETTINGS_KEY: ['settings'],
      usePeerSettings: () => ({}),
      useSettings: () => ({}),
    },
    './CustomSelect': { CustomSelect: CustomSelectSym, HealthDot: 'HealthDot' },
    './modelSort': { sortModels: (items) => items.map((item) => ({ item, family: { label: 'Default' } })) },
    './launch': launchMod,
    './opWords': { opWords: (p, m) => m || p },
    './sendOp': { sendOp: async () => ({ phase: 'done' }) },
    './settings.css': {},
    './launch.css': {},
    './picker.css': {},
  };
  new Function('exports', 'require', js)(mod.exports, (k) => stub[k] ?? {});
  return mod.exports.LaunchPanel;
}

function walk(node, visit) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const item of node) walk(item, visit);
    return;
  }
  visit(node);
  if (node.props?.children !== undefined) walk(node.props.children, visit);
}

function textOf(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (typeof node === 'object') return textOf(node.props?.children);
  return '';
}

const SAMPLE_WORKSPACES = [
  { name: 'workspace', device: '', harnesses: [] },
  { name: 'covey', device: '', harnesses: [] },
  { name: '难度标签', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: '罗小黑游戏', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: '汇报文档', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: 'people', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: 'AIstory', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: '回流分析', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: 'bad_patten', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: '0414_ds', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: '作画过程', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: 'mac', device: '', exec_node: 'mac', exec_online: true, harnesses: ['agy', 'claude', 'codex'] },
  { name: 'win-pc', device: '', exec_node: 'win-pc', exec_online: false, harnesses: ['agy', 'claude', 'codex'] },
];

const SAMPLE_DATA = {
  models: [
    {
      key: 'agy:gemini-4-neon',
      harness: 'agy',
      harness_title: 'Antigravity',
      provider: '',
      provider_title: '自带',
      label: 'Gemini 4 Neon',
      budgets: [{ value: 'high', text: '高' }],
      default_budget: 'high',
      start_budget: 'high',
      redaction: true,
      work_modes: [],
    },
  ],
  workspaces: SAMPLE_WORKSPACES,
  run_modes: [
    { value: 'direct', text: '原目录' },
    { value: 'worktree', text: '独立 worktree' },
  ],
  preselect: {
    model: 'agy:gemini-4-neon',
    effort: 'high',
    work_mode: '',
    redaction: 'off',
    workspace: 'workspace',
    run_mode: 'direct',
  },
};

test('remoteExecNodes 按 exec_node 聚合且优先默认同名工作区，workspacesForExecNode 精准过滤', () => {
  const launch = loadLaunchModule();
  const groups = launch.remoteExecNodes(SAMPLE_WORKSPACES);
  assert.deepEqual(groups.map((g) => g.node), ['mac', 'win-pc']);
  assert.equal(groups[0].workspaces.length, 10);
  assert.equal(groups[0].defaultWorkspace.name, 'mac');
  assert.equal(groups[0].online, true);
  assert.equal(groups[1].workspaces.length, 1);
  assert.equal(groups[1].defaultWorkspace.name, 'win-pc');
  assert.equal(groups[1].online, false);

  // 无同名工作区时取该节点首个；exec_online 未知时 online 为 undefined
  const custom = launch.remoteExecNodes([
    { name: 'repo-a', exec_node: 'gpu-box', harnesses: ['codex'] },
    { name: 'repo-b', exec_node: 'gpu-box', harnesses: ['codex'] },
  ]);
  assert.equal(custom.length, 1);
  assert.equal(custom[0].defaultWorkspace.name, 'repo-a');
  assert.equal(custom[0].online, undefined);

  assert.deepEqual(
    launch.workspacesForExecNode(SAMPLE_WORKSPACES, undefined).map((w) => w.name),
    ['workspace', 'covey'],
  );
  assert.equal(launch.workspacesForExecNode(SAMPLE_WORKSPACES, 'mac').length, 10);
  assert.deepEqual(
    launch.workspacesForExecNode(SAMPLE_WORKSPACES, 'win-pc').map((w) => w.name),
    ['win-pc'],
  );
});

test('LaunchPanel 执行位置按节点聚合不平铺 9 个 mac-repos，选中远端后下方展示工作目录选择器', () => {
  const launch = loadLaunchModule();
  const LaunchPanel = loadLaunchPanel(launch);

  // 1) 本机选中态
  let sel = { ...SAMPLE_DATA.preselect, workspace: 'covey' };
  const edits = [];
  const makeBox = (extra = {}) => ({
    data: SAMPLE_DATA,
    sel,
    edit: (fn) => {
      sel = fn(SAMPLE_DATA, sel);
      edits.push(sel.workspace);
    },
    setRedaction: () => {},
    ...extra,
  });

  const treeLocal = LaunchPanel({ box: makeBox() });
  const placeGroups = [];
  const selects = [];
  walk(treeLocal, (n) => {
    if (n.props?.['aria-label'] === '执行位置') placeGroups.push(n);
    if (n.type === CustomSelectSym) selects.push(n.props);
  });
  assert.equal(placeGroups.length, 1);
  const placeButtons = [];
  walk(placeGroups[0], (n) => {
    if (n.type === 'button') placeButtons.push(n);
  });
  assert.deepEqual(
    placeButtons.map((b) => textOf(b)),
    ['本机', '远端 · mac', '远端 · win-pc（离线）'],
  );
  assert.equal(placeButtons[0].props['aria-checked'], true);
  assert.equal(placeButtons[1].props['aria-checked'], false);
  assert.equal(placeButtons[2].props.disabled, true);

  const localWsSel = selects.find((s) => s.label === '工作区');
  assert.ok(localWsSel);
  assert.deepEqual(localWsSel.options.map((o) => o.value), ['workspace', 'covey']);
  assert.ok(selects.some((s) => s.label === '运行方式'));

  // 点「远端 · mac」切换到默认目录 mac
  placeButtons[1].props.onClick();
  assert.equal(sel.workspace, 'mac');
  assert.equal(sel.run_mode, 'direct');

  // 2) 远端 mac（子目录「难度标签」）选中态
  sel = { ...sel, workspace: '难度标签' };
  edits.length = 0;
  const treeRemote = LaunchPanel({ box: makeBox() });
  const remotePlaceButtons = [];
  const remoteSelects = [];
  const notes = [];
  walk(treeRemote, (n) => {
    if (n.props?.['aria-label'] === '执行位置') {
      walk(n, (b) => { if (b.type === 'button') remotePlaceButtons.push(b); });
    }
    if (n.type === CustomSelectSym) remoteSelects.push(n.props);
    if (n.props?.className === 'mp-exec-note') notes.push(textOf(n));
  });
  assert.deepEqual(
    remotePlaceButtons.map((b) => textOf(b)),
    ['本机', '远端 · mac', '远端 · win-pc（离线）'],
  );
  assert.equal(remotePlaceButtons[0].props['aria-checked'], false);
  assert.equal(remotePlaceButtons[1].props['aria-checked'], true);

  // 重复点击当前已选中的「远端 · mac」不重置子目录
  remotePlaceButtons[1].props.onClick();
  assert.equal(edits.length, 0);
  assert.equal(sel.workspace, '难度标签');

  // 下方渲染「工作目录」选择器，含全部 10 个 mac 目录，且不渲染「运行方式」
  const remoteDirSel = remoteSelects.find((s) => s.label === '工作目录');
  assert.ok(remoteDirSel, '选中远端时必须渲染工作目录选择器');
  assert.equal(remoteDirSel.value, '难度标签');
  assert.equal(remoteDirSel.options.length, 10);
  assert.equal(remoteDirSel.options.find((o) => o.value === 'mac')?.text, 'mac（默认目录）');
  assert.equal(remoteDirSel.options.find((o) => o.value === '难度标签')?.text, '难度标签');
  assert.equal(remoteDirSel.options.find((o) => o.value === '罗小黑游戏')?.text, '罗小黑游戏');
  assert.ok(!remoteSelects.some((s) => s.label === '运行方式'));
  assert.match(notes[0] ?? '', /工作目录：难度标签/u);

  // 在工作目录选择器里切换至「罗小黑游戏」
  remoteDirSel.onPick('罗小黑游戏');
  assert.equal(sel.workspace, '罗小黑游戏');
  assert.equal(sel.run_mode, 'direct');

  // 点「本机」切回本机默认工作区
  remotePlaceButtons[0].props.onClick();
  assert.equal(sel.workspace, 'workspace');

  // 3) fixedPlace（负责人换配置）不渲染执行位置和工作目录
  const treeFixed = LaunchPanel({ box: makeBox({ fixedPlace: true }) });
  const fixedSelects = [];
  let hasPlaceRow = false;
  walk(treeFixed, (n) => {
    if (n.props?.['aria-label'] === '执行位置') hasPlaceRow = true;
    if (n.type === CustomSelectSym) fixedSelects.push(n.props);
  });
  assert.equal(hasPlaceRow, false);
  assert.ok(!fixedSelects.some((s) => s.label === '工作区' || s.label === '工作目录'));
});

test('ConfigBar 选中远端工作目录时保留「远端 · mac」徽标并在摘要里显式标出工作目录名', () => {
  const js = transpileCjs('client/src/cv/ConfigBar.tsx');
  const mod = { exports: {} };
  const jsx = (type, props) => ({ type, props: props || {} });
  const stub = {
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: FragmentSym },
    react: {
      default: {},
      useCallback: (fn) => fn,
      useEffect: () => {},
      useLayoutEffect: () => {},
      useMemo: (fn) => fn(),
      useRef: (v) => ({ current: v }),
      useState: (v) => [v, () => {}],
    },
    'react-dom': { createPortal: (x) => x },
    'react-router-dom': { useLocation: () => ({ key: 'loc', search: '' }) },
    'lucide-react': { ChevronDown: 'i', ChevronUp: 'i', Server: 'i' },
    '@tanstack/react-query': { useQueryClient: () => ({ invalidateQueries: () => {} }) },
    sonner: { toast: { loading: () => 1, success: () => {}, error: () => {}, message: () => {} } },
    '@client/src/api/peer': {
      displayWorkspaceForNode: (w) => w,
      getPeerByUrl: () => null,
      normalizePeerLaunchData: (x) => x,
      peerUrlForTopic: () => undefined,
      rawPeerWorkspace: (w) => w,
      topicNodeInfo: () => ({ isPeer: false, label: '主节点', nodeId: 'local' }),
    },
    '@client/src/hooks/use-breakpoint': { useIsDesktop: () => true },
    '@client/src/hooks/use-workbench': {
      newOpId: () => 'op-1',
      SNAPSHOT_KEY: ['snap'],
      turnsKey: () => ['turns'],
      usePeers: () => [],
      useSettingsForTopic: () => ({ data: { data: { launch: SAMPLE_DATA } } }),
    },
    './LaunchPanel': { LaunchPanel: 'LaunchPanel' },
    './CustomSelect': { HealthDot: 'HealthDot' },
    './workspaceView': workspaceView,
    './Sheet': { Sheet: 'Sheet' },
    './lib': { engineText: () => '' },
    './opWords': { opWords: (p, m) => m || p, plainReceipt: (s) => s, STOPPING_WORD: '停止中' },
    './sendOp': { sendOp: async () => ({ phase: 'done' }) },
    './switchOpen': { onOpenSwitch: () => () => {} },
    './switchConfig': {
      canLeadRunningSwitch: () => false,
      canTopicRunningSwitch: () => false,
      changedFields: () => [],
      fromConfig: (_d, c) => c,
      leadData: (d) => d,
      leadRunningBlock: () => '',
      switchBlock: () => '',
      topicRunningBlock: () => '',
    },
    './popPlace': { popPlace: () => ({ left: 0, width: 400, bottom: 0, room: 500 }) },
    './launch.css': {},
    './composer.css': {},
    './picker.css': {},
  };
  new Function('exports', 'require', js)(mod.exports, (k) => stub[k] ?? {});
  const ConfigBar = mod.exports.ConfigBar;

  const renderLabel = (wsName) => {
    const topic = {
      key: 't-1',
      kind: 'topic',
      harness: 'agy',
      config: { model: 'agy:gemini-4-neon', effort: 'high', work_mode: '', workspace: wsName, run_mode: 'direct', redaction: 'off' },
    };
    const tree = ConfigBar({ topic, workspace: wsName, busy: false });
    let badge = '';
    let tx = '';
    walk(tree, (n) => {
      if (n.props?.['data-testid'] === 'config-node-badge') badge = textOf(n);
      if (n.props?.className === 'cfg-tx') tx = textOf(n);
    });
    return { badge, tx };
  };

  assert.deepEqual(renderLabel('难度标签'), {
    badge: '远端 · mac',
    tx: '模型在主节点 · 工作区 难度标签 · Antigravity · Gemini 4 Neon',
  });
  assert.deepEqual(renderLabel('mac'), {
    badge: '远端 · mac',
    tx: '模型在主节点 · Antigravity · Gemini 4 Neon',
  });
  assert.deepEqual(renderLabel('covey'), {
    badge: '主节点',
    tx: '工作区 covey · Antigravity · Gemini 4 Neon',
  });
});

test('LaunchPanel 新建入口隐藏工作区与运行方式，换配置入口仍可直接修改', () => {
  const LaunchPanel = loadLaunchPanel(loadLaunchModule());
  const base = { data: SAMPLE_DATA, sel: { ...SAMPLE_DATA.preselect, workspace: 'covey' } };
  const render = (box) => {
    const labels = [];
    const toggles = [];
    walk(LaunchPanel({ box, className: 'flat' }), (n) => {
      if (n.type === CustomSelectSym) labels.push(n.props.label);
      if (n.props.className === 'lx-advanced') toggles.push(n.props['aria-expanded']);
    });
    return { labels, toggles };
  };
  const fresh = render({ ...base, projectKey: '', projects: [] });
  assert.deepEqual(fresh.toggles, [false]);
  assert.ok(!fresh.labels.includes('工作区') && !fresh.labels.includes('运行方式'));
  const change = render(base);
  assert.deepEqual(change.toggles, []);
  assert.ok(change.labels.includes('工作区') && change.labels.includes('运行方式'));
});
