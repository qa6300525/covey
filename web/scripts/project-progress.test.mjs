import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { difference, matchesAttempt, progressHomeMode, progressLayout } from '../client/src/cv/progressGraph.ts';
import { isProgressNode, isProgressSummary } from '../shared/projectProgress.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(ROOT, 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

function loadProgressHome(mocks = {}) {
  const absPath = join(CV, 'ProgressHome.tsx');
  const src = readFileSync(absPath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (Object.prototype.hasOwnProperty.call(mocks, id)) return mocks[id];
    throw new Error(`Unexpected require in ProgressHome.tsx: ${id}`);
  };
  new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
  return mod.exports.ProgressHome;
}

function findElement(node, predicate) {
  if (!node || typeof node !== 'object') return null;
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = findElement(child, predicate);
      if (hit) return hit;
    }
    return null;
  }
  if (predicate(node)) return node;
  return findElement(node.props?.children, predicate);
}

const metric = { name: '命中率', value: 65.85, unit: '%', basis: '同批样本' };
const fact = {
  id: 'p1.1', topic_key: 'a'.repeat(64), job_id: '1', title: '复算', group: '分批', at: 100,
  choice: '待复核', result: '未通过', evidence: '复算报告', metrics: [metric], outcome: 'done',
  history: [], history_count: 0, parents: [], corrects: '',
};
const link = (id) => ({ id, kind: '演进', part: '分批' });
test('兼容未开启、旧快照、残缺数据和低质量指标', () => {
  const summary = { current: null, focus: { ...fact, sources: [] }, gap: '', gap_topic: '', total: 1, revision: '1'.repeat(16), next: '' };
  assert.equal(isProgressSummary(summary), true);
  for (const v of [null, undefined, {}, { ...summary, current: { title: '空' } }]) assert.equal(isProgressSummary(v), false);
  assert.equal(isProgressNode(fact), true);
  for (const v of [{ metrics: [{ ...metric, value: NaN }] }, { metrics: [{ ...metric, basis: '' }] },
    { parents: [{}] }, { title: {} }, { job_id: '3' }, { history: [null] }]) {
    assert.equal(isProgressNode({ ...fact, ...v }), false);
  }
});
test('指标同时检查名称、单位和条件，百分比相减是百分点', () => {
  assert.equal(difference(metric, { ...metric, value: 64.75 }), '+1.1 个百分点');
  for (const change of [{ unit: '次' }, { name: '召回' }, { basis: '另一批样本' }]) {
    assert.equal(difference(metric, { ...metric, ...change }), '口径不同');
  }
});
test('搜索覆盖话题号、任务号、路线和证据', () => {
  for (const q of ['t42', '#1', '分批', '复算报告']) assert.equal(matchesAttempt(fact, q, 42), true);
  assert.equal(matchesAttempt(fact, 't33', 42), false);
});
test('分叉合流及大图布局不重叠，无来源的尝试不补连线', () => {
  const nodes = Array.from({ length: 240 }, (_, i) => ({
    ...fact, id: `p${i + 1}.1`, job_id: String(i + 1),
    parents: i < 2 ? [] : [link(`p${i}.1`), link(`p${i - 1}.1`)],
  }));
  const layout = progressLayout(nodes);
  assert.equal(layout.edges.length, 476);
  assert.equal(new Set([...layout.positions.values()].map((p) => `${p.x},${p.y}`)).size, 240);
  assert.deepEqual(progressLayout([...nodes].reverse()).positions, layout.positions);
  for (const edge of layout.edges) {
    assert.ok(layout.positions.get(edge.id).x < layout.positions.get(edge.to).x);
    assert.doesNotMatch(edge.path, /NaN|undefined/);
  }
  assert.equal(progressLayout([nodes[2]]).edges.length, 0);
});

test('移动视口默认收起逻辑：手机窄屏隐藏工具行/指标/正文，桌面端保持默认展开', () => {
  assert.deepEqual(progressHomeMode(false, false), {
    collapsed: true,
    showTools: false,
    showMetrics: false,
    showBody: false,
    toggleLabel: '展开完整进展',
    toggleExpanded: false,
  });
  assert.deepEqual(progressHomeMode(false, true), {
    collapsed: true,
    showTools: false,
    showMetrics: false,
    showBody: false,
    toggleLabel: '收起完整进展',
    toggleExpanded: true,
  });
  assert.deepEqual(progressHomeMode(true, false), {
    collapsed: false,
    showTools: true,
    showMetrics: true,
    showBody: true,
    toggleLabel: '展开完整进展',
    toggleExpanded: false,
  });
});

test('移动视口 ProgressHome 渲染回归：默认完全收起、手动展开/收起闭环、桌面端不变', () => {
  const icon = (name) => () => React.createElement('svg', { 'data-icon': name });
  const ProgressHome = loadProgressHome({
    react: React,
    'react-router-dom': {
      Link: ({ to, className, children }) => React.createElement('a', { href: to, className }, children),
    },
    'lucide-react': {
      ChevronDown: icon('chevron-down'),
      GitMerge: icon('git-merge'),
      Search: icon('search'),
    },
    './lib': {
      isRunning: () => false,
      isWaiting: () => false,
    },
    './progressGraph': { progressHomeMode },
    './SessionChip': {
      SessionChip: () => React.createElement('span', { className: 'sx-mock' }, '18.5 万'),
    },
    './projectProgress.css': {},
  });

  const prevStorage = globalThis.localStorage;
  globalThis.localStorage = {
    getItem: () => 'old-rev',
    setItem: () => {},
  };
  try {
    const project = {
      key: 'p-covey',
      goal: '完成并上线 Covey 协作体验改造',
      status: 'active',
      progress_summary: {
        revision: 'new-rev-12345678',
        total: 12,
        gap: '主人 12-03 答：还没碰到新卡，晚点再说',
        gap_topic: '',
        next: '本次上线验收完成，真实派活留待自然使用观察。',
        current: {
          ...fact,
          id: 'p419.6',
          title: '后台已上线并完成回读',
          group: '交付',
          choice: '采用',
          metrics: [],
          sources: ['T419 第六轮修复 7d...'],
        },
        focus: null,
      },
    };
    const lead = { key: 'lead-1', title: '负责人', number: null };
    const topics = Array.from({ length: 49 }, (_, i) => ({ key: `t-${i}`, title: `话题 ${i}`, number: i + 1 }));
    const taken = new Set();

    // 1. 手机窄屏默认态：仅保留单行收起条（进展有更新 + 展开完整进展），不渲染工具行/指标/正文
    const mobileHtml = renderToStaticMarkup(
      React.createElement(ProgressHome, {
        p: project,
        topics,
        lead,
        taken,
        expanded: false,
        open: () => {},
        close: () => {},
        desktop: false,
      }),
    );
    assert.match(mobileHtml, /class="pg-home pg-collapsed"/u);
    assert.match(mobileHtml, /data-collapsed="true"/u);
    assert.match(mobileHtml, /进展有更新/u);
    assert.match(mobileHtml, /展开完整进展/u);
    assert.match(mobileHtml, /aria-expanded="false"/u);
    assert.doesNotMatch(mobileHtml, /pg-tools|找路线|49 个话题|18\.5 万/u, '手机默认收起态不得渲染顶部工具行');
    assert.doesNotMatch(mobileHtml, /pg-metrics|pg-body|pg-mini|pg-lines|当前采用|缺口|下一步/u, '手机默认收起态不得渲染摘要主体');

    // 2. 手动点击“展开完整进展”打开，再次点击可收起
    const events = [];
    const reactMock = {
      ...React,
      useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
      useEffect: () => {},
    };
    const DirectHome = loadProgressHome({
      react: reactMock,
      'react-router-dom': {
        Link: ({ to, className, children }) => React.createElement('a', { href: to, className }, children),
      },
      'lucide-react': {
        ChevronDown: icon('chevron-down'),
        GitMerge: icon('git-merge'),
        Search: icon('search'),
      },
      './lib': { isRunning: () => false, isWaiting: () => false },
      './progressGraph': { progressHomeMode },
      './SessionChip': { SessionChip: () => null },
      './projectProgress.css': {},
    });
    const collapsedTree = DirectHome({
      p: project,
      topics,
      lead,
      taken,
      expanded: false,
      open: (id) => events.push(['open', id]),
      close: () => events.push(['close']),
      desktop: false,
    });
    const openBtn = findElement(collapsedTree, (el) => el.type === 'button' && el.props?.className === 'pg-toggle');
    assert.ok(openBtn, '收起态应存在展开按钮');
    assert.equal(openBtn.props['aria-expanded'], false);
    openBtn.props.onClick();
    assert.deepEqual(events, [['open', 'p419.6']], '点击“展开完整进展”应触发 open');

    const expandedTree = DirectHome({
      p: project,
      topics,
      lead,
      taken,
      expanded: true,
      open: (id) => events.push(['open', id]),
      close: () => events.push(['close']),
      desktop: false,
    });
    const closeBtn = findElement(expandedTree, (el) => el.type === 'button' && el.props?.className === 'pg-toggle');
    assert.ok(closeBtn, '展开态应存在收起按钮');
    assert.equal(closeBtn.props['aria-expanded'], true);
    closeBtn.props.onClick();
    assert.deepEqual(events, [['open', 'p419.6'], ['close']], '再次点击应触发 close 收起');

    // 3. 桌面端默认态：保持现有完整展示行为（工具行 + 指标 + 路径缩略图 + 缺口/下一步）
    const desktopHtml = renderToStaticMarkup(
      React.createElement(ProgressHome, {
        p: project,
        topics,
        lead,
        taken,
        expanded: false,
        open: () => {},
        close: () => {},
        desktop: true,
      }),
    );
    assert.match(desktopHtml, /class="pg-home"/u);
    assert.doesNotMatch(desktopHtml, /pg-collapsed|data-collapsed/u);
    assert.match(desktopHtml, /pg-tools/u);
    assert.match(desktopHtml, /49 个话题/u);
    assert.match(desktopHtml, /找路线/u);
    assert.match(desktopHtml, /pg-metrics/u);
    assert.match(desktopHtml, /pg-body/u);
    assert.match(desktopHtml, /pg-mini/u);
    assert.match(desktopHtml, /缺口/u);
    assert.match(desktopHtml, /下一步/u);
  } finally {
    globalThis.localStorage = prevStorage;
  }
});

test('移动视口键盘弹起与输入区不重叠护栏：同源断点、feedwrap 裁切与 kb-open 隐藏进度条', () => {
  const bp = readFileSync(join(ROOT, 'client', 'src', 'hooks', 'use-breakpoint.ts'), 'utf8');
  const page = readCv('ProjectPage.tsx');
  const css = readCv('projectProgress.css');
  const mob = readCv('mobile-native.css');
  const covey = readCv('covey.css');

  // 断点同源（<1024px 走手机端）且 ProjectPage 透传 desktop 与 close，并保留 feedOverlay 收起按钮
  assert.match(bp, /min-width:\s*1024px/u);
  assert.match(page, /<ProgressHome[^>]*\bclose=\{close\}[^>]*\bdesktop=\{desktop\}/u);
  assert.match(page, /className="pg-toggle"\s+aria-expanded\s+onClick=\{close\}>收起并返回对话/u);

  // 收起态单行紧凑，避免挤压对话与输入区
  assert.match(css, /\.cv \.pg-home\.pg-collapsed\s*\{[^}]*container-type:\s*normal/u);
  assert.match(css, /\.cv \.pg-home\.pg-collapsed \.pg-title\s*\{[^}]*flex-wrap:\s*nowrap/u);

  // 硬防重叠：手机端 .feedwrap 裁切溢出，.pg-layer 自身裁切，键盘弹起态彻底隐藏 .pg-home
  assert.match(css, /\.cv\.m \.feedwrap\s*\{[^}]*overflow:\s*hidden/u);
  assert.match(css, /\.cv \.pg-layer\s*\{[^}]*overflow:\s*hidden/u);
  assert.match(css, /\.cv\.m\.kb-open \.pg-home\s*\{[^}]*display:\s*none/u);

  // 键盘弹起时即便处于展开态（如 ProgressBoard 搜索打字），仍保持紧凑可滚动，不压住 .mcomp 输入框与发送按钮
  assert.match(css, /\.cv\.m\.kb-open \.pg-split\s*\{[^}]*overflow:\s*auto/u);
  assert.match(covey, /\.cv \.conv\s*\{[^}]*display:\s*flex;\s*flex-direction:\s*column;\s*overflow:\s*hidden/u);
  assert.match(mob, /\.cv\.m\.kb-open\s*\{[^}]*height:\s*var\(--vvh,\s*100%\)/u);
  assert.match(mob, /\.cv\.m\.kb-open \.mcomp\s*\{[^}]*margin-bottom:\s*0/u);
});

test('融合回归：收起条能直接拆出新专项，点击不展开进展，桌面只在找路线旁显示一次', () => {
  const Home = loadProgressHome({
    react: { ...React, useState: () => ['older', () => {}], useEffect: () => {} },
    'react-router-dom': { Link: ({ children }) => React.createElement('a', null, children) },
    'lucide-react': { GitMerge: 'svg', ChevronDown: 'svg', Search: 'svg' },
    './lib': { isRunning: () => false, isWaiting: () => false },
    './progressGraph': { progressHomeMode },
    './SessionChip': { SessionChip: () => null },
    './projectProgress.css': {},
  });
  const events = [];
  const props = {
    p: { key: 'demo', progress_summary: { revision: 'new', gap: '缺口', next: '下一步', current: { ...fact, sources: [] } } },
    topics: [{ key: 'topic', number: 1 }], lead: {}, taken: new Set(), expanded: false,
    open: () => events.push('open'), close: () => events.push('close'),
    splitAction: React.createElement('button', { className: 'split-open', onClick: () => events.push('split') }, '拆出新专项'),
  };
  const mobile = Home({ ...props, desktop: false });
  const row = findElement(mobile, (el) => el.props?.className === 'pg-title');
  const split = findElement(row, (el) => el.props?.className === 'split-open');
  assert.ok(split, '拆出新专项应直接位于收起条内');
  const toggle = findElement(row, (el) => el.props?.className === 'pg-toggle');
  assert.equal(toggle.props['aria-expanded'], false);
  split.props.onClick();
  assert.deepEqual(events, ['split']);
  const html = renderToStaticMarkup(mobile);
  assert.equal(html.match(/拆出新专项/gu)?.length, 1);
  assert.doesNotMatch(html, /pg-tools|pg-metrics|pg-body|缺口|下一步/u);
  const desktop = Home({ ...props, desktop: true });
  const tools = findElement(desktop, (el) => el.props?.className === 'pg-tools');
  assert.match(renderToStaticMarkup(tools), /找路线.*拆出新专项/u);
  assert.equal(renderToStaticMarkup(desktop).match(/拆出新专项/gu)?.length, 1);
});

test('融合回归：软键盘打开时连同拆分入口一起隐藏，收起条不另起一行', () => {
  const page = readCv('ProjectPage.tsx');
  const css = readCv('projectProgress.css');
  assert.match(page, /<ProgressHome[^>]*splitAction=\{splitAction\}[^>]*desktop=\{desktop\}/u);
  assert.match(css, /\.cv \.pg-home\.pg-collapsed \.pg-title\s*\{[^}]*flex-wrap:\s*nowrap/u);
  assert.match(css, /\.pg-collapsed \.pg-title \.split-open\s*\{[^}]*flex:\s*none/u);
  assert.match(css, /\.cv\.m\.kb-open \.pg-home\s*\{[^}]*display:\s*none/u);
  assert.match(css, /\.cv\.m\.kb-open \.pg-legend\s*\{[^}]*display:\s*none/u);
});
