// W50 UI-A4：基于本地快照的 0ms ⌘K 命令面板单测与护栏守卫。
// 运行：node --import ./scripts/alias.mjs --test scripts/ui-a4-command-palette.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { performance } from 'node:perf_hooks';
import {
  registerPeerTopic,
  resetPeerRegistry,
  setPeerInfos,
} from '../client/src/api/peer.ts';
import {
  buildQuickSections,
  buildScopeOptions,
  flatQuickItems,
  getSearchIndex,
  isStandalonePwa,
  moveQuickIndex,
  parseAtScope,
  parseSearchTerms,
  resetSearchIndexCache,
  searchProjectsIndexed,
  searchTopicsIndexed,
  shouldInterceptDigitShortcut,
} from '../client/src/cv/searchIndex.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

function makeTopic(over = {}) {
  return {
    key: 't-default',
    number: 1,
    title: '默认话题',
    kind: 'topic',
    project_key: null,
    state: '做完',
    tone: 'done',
    unseen: false,
    updated_at: 1_700_000_000,
    harness: 'agy',
    model: 'gemini-4-neon',
    latest: '',
    latest_role: 'assistant',
    round: 1,
    started_at: 1_700_000_000,
    context: null,
    running: null,
    ...over,
  };
}

function makeProject(over = {}) {
  return {
    key: 'proj-health',
    title: 'Covey使用状态巡检与优化',
    goal: '每周巡检与 UI 优化',
    status: '在做',
    status_reason: '',
    lead_topic_key: 'lead-health',
    started_at: 1_700_000_000,
    topic_keys: [],
    memory: [],
    library: [],
    updated_at: 1_700_001_000,
    lane: 'side',
    counts: { topics: 3, waiting: 1, running: 1 },
    ...over,
  };
}

test('UI-A4：getSearchIndex 按引用复用缓存并正确划分置顶、等你和在做、最近与多节点 T 号', () => {
  resetPeerRegistry();
  resetSearchIndexCache();

  const peers = [{ url: 'node:linux-01', label: '远端 Linux' }];
  setPeerInfos(peers);
  registerPeerTopic('peer-t12', 'node:linux-01');

  const projects = [makeProject()];
  const topics = [
    makeTopic({ key: 'butler', number: null, title: '管家', kind: 'butler' }),
    makeTopic({ key: 't-pin', number: 10, title: '长期置顶巡检', pinned_at: 100, tone: 'idle', state: '空闲', updated_at: 1_700_000_100 }),
    makeTopic({ key: 't-wait', number: 325, title: 'Batch 7 升级窗口确认', project_key: 'proj-health', tone: 'waiting', state: '等你', updated_at: 1_700_000_500 }),
    makeTopic({ key: 't-run', number: 328, title: 'UI-A4 命令面板', project_key: 'proj-health', tone: 'running', state: '在做', updated_at: 1_700_000_600 }),
    makeTopic({ key: 't-q', number: 329, title: '由问题表判定的待答话题', tone: 'idle', state: '空闲', updated_at: 1_700_000_400 }),
    makeTopic({ key: 't-recent', number: 12, title: '主节点十二号话题', tone: 'done', state: '做完', updated_at: 1_700_000_900 }),
    makeTopic({ key: 'peer-t12', number: 12, node: 'linux-01', workspace: '远端 Linux / eval', title: '远端训练日志排查', tone: 'done', state: '做完', updated_at: 1_700_000_800 }),
    makeTopic({ key: 't-arch', number: 99, title: '已归档历史调研', archived: true, tone: 'done', state: '做完', updated_at: 1_700_000_999 }),
  ];
  const questions = [{ token: 'q1', topic_key: 't-q', turn_key: null, questions: [], state: 'open', answer: null }];

  const idx1 = getSearchIndex(topics, projects, questions, peers);
  const idx2 = getSearchIndex(topics, projects, questions, peers);
  assert.equal(idx1, idx2, '同快照引用应命中 O(1) 缓存');
  assert.equal(idx1.hasButler, true);
  assert.deepEqual(idx1.pinned.map((x) => x.key), ['t-pin']);
  // 等你（含 questions 判定）排在做之前
  assert.deepEqual(idx1.live.map((x) => x.key), ['t-wait', 't-q', 't-run']);
  // 归档话题不进入空态最近列表
  assert.equal(idx1.recentTop.some((x) => x.key === 't-arch'), false);
  // 同号跨节点：主节点优先，远端节点不丢失且带 T246 节点名
  const num12 = idx1.byNumber.get(12) ?? [];
  assert.deepEqual(num12.map((x) => x.key), ['t-recent', 'peer-t12']);
  assert.equal(num12[0].isPeer, false);
  assert.equal(num12[1].isPeer, true);
  assert.equal(num12[1].nodeLabel, '远端 Linux');
});

test('UI-A4：T 号直达、多词过滤、归档穿透与 T246 远端节点徽标检索', () => {
  resetPeerRegistry();
  resetSearchIndexCache();

  const peers = [{ url: 'node:gpu-box', label: '数据机 GPU' }];
  setPeerInfos(peers);
  registerPeerTopic('peer-77', 'node:gpu-box');

  const projects = [makeProject({ key: 'p1', title: '评测集建设' })];
  const topics = [
    makeTopic({ key: 't-local', number: 77, title: '主节点本地任务', project_key: 'p1', gist: { essence: '校验脚本' } }),
    makeTopic({ key: 'peer-77', number: 77, node: 'gpu-box', title: '远端推理吞吐压测', workspace: '数据机 GPU / bench' }),
    makeTopic({ key: 't-old', number: 88, title: '归档的命令行方案', archived: true }),
  ];
  const idx = getSearchIndex(topics, projects, [], peers);

  // T 号直达保留双节点同号条目
  const byT = searchTopicsIndexed(idx, parseSearchTerms('T 77'));
  assert.deepEqual(byT.map((x) => x.key), ['t-local', 'peer-77']);

  // 按远端节点名可 100% 检索远端话题，并在输出 QuickItem 上携带 nodeLabel
  const byNode = buildQuickSections({ index: idx, query: '数据机 GPU', scope: 'all' });
  const topicSec = byNode.find((s) => s.key === 'topics');
  assert.ok(topicSec && topicSec.items.length === 1);
  assert.equal(topicSec.items[0].topicKey, 'peer-77');
  assert.equal(topicSec.items[0].nodeLabel, '数据机 GPU');

  // 归档话题在搜索态可穿透查到并标注 archived
  const byArch = buildQuickSections({ index: idx, query: '命令行方案', scope: 'all' });
  const archSec = byArch.find((s) => s.key === 'topics');
  assert.ok(archSec && archSec.items.length === 1);
  assert.equal(archSec.items[0].archived, true);
  assert.match(archSec.items[0].sub, /已归档/);

  // 搜专项名时只命专项组，不拿专项下话题刷屏
  const byProj = buildQuickSections({ index: idx, query: '评测集', scope: 'all' });
  assert.equal(byProj.some((s) => s.key === 'projects' && s.items[0].title === '评测集建设'), true);
  assert.equal(byProj.some((s) => s.key === 'topics'), false);

  // 搜索专项索引本身也能命中目标字段
  const projHits = searchProjectsIndexed(idx, parseSearchTerms('UI 优化'));
  assert.equal(projHits.length, 1);
});

test('UI-A4：@负责人 作用域解析（@管家 / @专项名 / 输入中前缀提示）', () => {
  resetPeerRegistry();
  resetSearchIndexCache();

  const projects = [
    makeProject({ key: 'p-ui', title: 'Covey使用状态巡检与优化' }),
    makeProject({ key: 'p-old', title: '已收起旧专项', status: '收起' }),
  ];
  const topics = [
    makeTopic({ key: 'butler', number: null, title: '管家', kind: 'butler' }),
    makeTopic({ key: 't-butler', number: 201, title: '管家直管排障', project_key: null }),
    makeTopic({ key: 't-ui', number: 328, title: 'UI-A4 命令面板', project_key: 'p-ui' }),
  ];
  const idx = getSearchIndex(topics, projects);

  // 正在输入 @巡检（无空格）返回 prefix，芯片条实时过滤
  const typing = parseAtScope('@巡检', idx);
  assert.equal(typing.scope, null);
  assert.equal(typing.prefix, '巡检');
  const opts = buildScopeOptions(idx, typing.prefix);
  assert.deepEqual(opts.map((o) => o.scope), ['p-ui']);

  // 输入 `@巡检 面板` 自动锁定专项并剥离关键词
  const lockedProj = parseAtScope('@巡检 面板', idx);
  assert.equal(lockedProj.scope, 'p-ui');
  assert.equal(lockedProj.rest, '面板');
  const projSecs = buildQuickSections({ index: idx, query: lockedProj.rest, scope: lockedProj.scope });
  const projTopics = projSecs.find((s) => s.key === 'topics');
  assert.deepEqual(projTopics?.items.map((i) => i.topicKey), ['t-ui']);

  // 输入 `@管家 排障` 仅命中管家直管话题
  const lockedButler = parseAtScope('@管家 排障', idx);
  assert.equal(lockedButler.scope, 'butler');
  const butlerSecs = buildQuickSections({ index: idx, query: lockedButler.rest, scope: lockedButler.scope });
  assert.deepEqual(butlerSecs.find((s) => s.key === 'topics')?.items.map((i) => i.topicKey), ['t-butler']);
});

test('UI-A4：⌘1–9 安全门禁——面板关闭且非 PWA 时绝不抢 Chrome 标签页快捷键', () => {
  // 面板关闭 + 普通 Chrome 标签页：1–9 全部放行（返回 null）
  for (let d = 1; d <= 9; d += 1) {
    assert.equal(
      shouldInterceptDigitShortcut({
        dialogOpen: false,
        standalone: false,
        metaKey: true,
        ctrlKey: false,
        key: String(d),
        code: `Digit${d}`,
      }),
      null,
      `面板关闭且非 PWA 时 ⌘${d} 不得拦截`,
    );
  }

  // 面板打开：⌘1–9 与 Ctrl+1–9 均拦截并返回对应 1-based 序号
  assert.equal(
    shouldInterceptDigitShortcut({ dialogOpen: true, standalone: false, metaKey: true, ctrlKey: false, key: '1' }),
    1,
  );
  assert.equal(
    shouldInterceptDigitShortcut({ dialogOpen: true, standalone: false, metaKey: false, ctrlKey: true, key: '9', code: 'Digit9' }),
    9,
  );

  // PWA 独立窗口允许拦截
  assert.equal(
    shouldInterceptDigitShortcut({ dialogOpen: false, standalone: true, metaKey: true, ctrlKey: false, key: '3' }),
    3,
  );

  // 组合修饰键、IME 组合输入、0 或字母键一律放行
  assert.equal(shouldInterceptDigitShortcut({ dialogOpen: true, standalone: true, metaKey: true, ctrlKey: false, shiftKey: true, key: '2' }), null);
  assert.equal(shouldInterceptDigitShortcut({ dialogOpen: true, standalone: true, metaKey: true, ctrlKey: false, altKey: true, key: '2' }), null);
  assert.equal(shouldInterceptDigitShortcut({ dialogOpen: true, standalone: true, metaKey: true, ctrlKey: false, isComposing: true, key: '2' }), null);
  assert.equal(shouldInterceptDigitShortcut({ dialogOpen: true, standalone: true, metaKey: true, ctrlKey: false, key: '0' }), null);
  assert.equal(shouldInterceptDigitShortcut({ dialogOpen: true, standalone: true, metaKey: false, ctrlKey: false, key: '2' }), null);

  // isStandalonePwa 判定
  assert.equal(isStandalonePwa({ matchMedia: () => ({ matches: true }) }), true);
  assert.equal(isStandalonePwa({ matchMedia: () => ({ matches: false }), navigator: { standalone: true } }), true);
  assert.equal(isStandalonePwa({ matchMedia: () => ({ matches: false }), document: { documentElement: { classList: { contains: (c) => c === 'covey-standalone' } } } }), true);
  assert.equal(isStandalonePwa({ matchMedia: () => ({ matches: false }) }), false);

  // 上下键绕回边界
  assert.equal(moveQuickIndex(0, -1, 5), 4);
  assert.equal(moveQuickIndex(4, 1, 5), 0);
  assert.equal(moveQuickIndex(0, 1, 0), 0);
});

test('UI-A4：静默叠加服务端正文/产物结果，并始终保留现有 Search.tsx 语义搜索入口', () => {
  resetPeerRegistry();
  resetSearchIndexCache();

  const topics = [
    makeTopic({ key: 't-1', number: 1, title: '本地已命中话题' }),
  ];
  const idx = getSearchIndex(topics, []);
  const sections = buildQuickSections({
    index: idx,
    query: '本地',
    scope: 'all',
    serverHits: [
      { kind: 'topic', topic_key: 't-1', number: 1, title: '本地已命中话题', seq: null, role: 'assistant', snippet: '', at: 100, source: 'topic' },
      { kind: 'topic', topic_key: 't-2', number: 2, title: '服务端正文命中', seq: 15, role: 'assistant', snippet: '这里是本地部署说明', at: 200, source: 'message' },
      { kind: 'topic', topic_key: 't-3', number: 3, title: '服务端产物命中', seq: 8, role: 'assistant', snippet: 'report.md', artifact_name: '本地巡检报告.md', at: 300, source: 'artifact' },
    ],
  });

  const srv = sections.find((s) => s.key === 'server');
  assert.ok(srv, '应补充服务端正文与产物分组');
  assert.equal(srv.items.length, 2, '已命中且无 seq 的重复话题应去重');
  assert.equal(srv.items[0].to, '/topics/t-2?seq=15');
  assert.equal(srv.items[1].meta, '产物');

  const items = flatQuickItems(sections);
  const last = items[items.length - 1];
  assert.equal(last.kind, 'all');
  assert.equal(last.openFullSearch, true);
  assert.equal(last.to, '/search?q=%E6%9C%AC%E5%9C%B0');
});

test('UI-A4：1,000 条快照话题过滤耗时远低于 16ms 预算', () => {
  resetPeerRegistry();
  resetSearchIndexCache();

  const projects = Array.from({ length: 12 }, (_, i) => makeProject({
    key: `p-${i}`,
    title: `专项 ${i} 巡检与优化`,
    started_at: 1_700_000_000 + i * 100,
  }));
  const topics = Array.from({ length: 1000 }, (_, i) => makeTopic({
    key: `t-${i}`,
    number: i + 1,
    title: `自动化压测话题 ${i} ${i % 17 === 0 ? '命令面板快捷键' : '常规任务'}`,
    project_key: `p-${i % 12}`,
    tone: i < 20 ? 'running' : 'done',
    state: i < 20 ? '在做' : '做完',
    updated_at: 1_700_000_000 + i,
  }));

  const idx = getSearchIndex(topics, projects);
  const samples = [];
  for (let r = 0; r < 20; r += 1) {
    const t0 = performance.now();
    const secs = buildQuickSections({ index: idx, query: '命令面板 快捷键', scope: 'all' });
    const dt = performance.now() - t0;
    samples.push(dt);
    assert.ok(secs.find((s) => s.key === 'topics')?.items.length > 0);
  }
  samples.sort((a, b) => a - b);
  const p95 = samples[Math.floor(samples.length * 0.95)];
  assert.ok(p95 < 16, `1,000 条快照过滤 P95 应 < 16ms，实测 ${p95.toFixed(2)}ms`);
});

test('UI-A4 护栏：保留 Search.tsx / Shell.tsx 契约、T246 节点徽标与手机视口样式', () => {
  const dialogSrc = readWeb('client/src/cv/SearchDialog.tsx');
  const searchSrc = readWeb('client/src/cv/Search.tsx');
  const shellSrc = readWeb('client/src/cv/Shell.tsx');
  const cssSrc = readWeb('client/src/cv/search.css');

  // SearchDialog 接入本地索引、保留 SearchPanel 切换入口、带 T246 徽标、卸载清监听
  assert.match(dialogSrc, /from '\.\/searchIndex'/u);
  assert.match(dialogSrc, /<SearchPanel /u);
  assert.match(dialogSrc, /data-testid="qs-open-full-search"/u);
  assert.match(dialogSrc, /data-testid="qs-peer-badge"/u);
  assert.match(dialogSrc, /shouldInterceptDigitShortcut/u);
  assert.match(dialogSrc, /removeEventListener\('keydown', onKeyDown, true\)/u);

  // Shell.tsx 条件挂载 SearchDialog，确保面板关闭时零快捷键监听
  assert.match(shellSrc, /\{searchOpen \? <SearchDialog onClose=\{\(\) => setSearchOpen\(false\)\} \/> : null\}/u);

  // Search.tsx 原有后端全文与语义搜索完整保留
  assert.match(searchSrc, /useSemanticSearch/u);
  assert.match(searchSrc, /export const SearchPanel/u);

  // search.css 保留 Search.tsx 原有类并包含手机视口（.cv.m）命令面板适配
  assert.match(cssSrc, /\.cv \.search-panel/u);
  assert.match(cssSrc, /\.cv \.search-input-row/u);
  assert.match(cssSrc, /\.cv\.m \.search-dialog\.qs-dialog/u);

  // 短标签守卫：SearchDialog.tsx 复用已登记的 short 类，不引入未登记短标签类名
  assert.match(dialogSrc, /className="short qs-scope"/u);
  assert.doesNotMatch(dialogSrc, /qs-scope-tag/u);
});
