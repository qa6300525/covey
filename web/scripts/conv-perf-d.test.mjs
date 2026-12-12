// 长对话滚动、流式渲染、去重绘与去布局抖动单测与防线。跑：npm run test:conv-perf
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '../client/src');
const CV = path.join(SRC, 'cv');
const readSrc = (rel) => fs.readFileSync(path.join(SRC, rel), 'utf8');

function loadTsx(rel, stubs = {}) {
  const filePath = path.join(SRC, rel);
  const src = fs.readFileSync(filePath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    if (id.endsWith('.css')) return {};
    return new Proxy(
      {},
      {
        get(_t, prop) {
          if (prop === '__esModule') return true;
          if (prop === 'default') return () => null;
          return () => null;
        },
      },
    );
  };
  const fn = new Function('require', 'module', 'exports', outputText);
  fn(fakeRequire, mod, mod.exports);
  return mod.exports;
}

test('TurnAttachments 去除 useSnapshot 直连、加 React.memo，轻量状态索引仅在对应话题变化时通知', () => {
  const src = readSrc('cv/AnswerFoot.tsx');
  assert.doesNotMatch(src, /const\s*\{\s*data:\s*snap\s*\}\s*=\s*useSnapshot\(\)/u, 'TurnAttachments 不得直接订阅整份快照');
  assert.match(src, /export const TurnAttachments\b[\s\S]{0,120}= React\.memo\(/u, 'TurnAttachments 必须使用 React.memo');
  assert.match(src, /export const AnswerFoot\b[\s\S]{0,400}= React\.memo\(/u, 'AnswerFoot 必须使用 React.memo');

  const reactStub = {
    default: { memo: (c) => c, createContext: () => ({ Provider: () => null }) },
    memo: (c) => c,
    createContext: () => ({ Provider: () => null }),
    useContext: () => null,
    useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    useSyncExternalStore: () => undefined,
  };
  const mod = loadTsx('cv/AnswerFoot.tsx', {
    react: reactStub,
    './lib': {
      harnessName: (h, t) => t || h,
      isRunning: (t) => t.state === '在做',
      isWaiting: (t) => t.state === '等你',
      turnStats: () => null,
    },
  });
  assert.equal(typeof mod.syncTopicStatusIndex, 'function', '需导出轻量索引同步函数 syncTopicStatusIndex');
  assert.equal(typeof mod.subscribeTopicChipStatus, 'function', '需导出按话题 key 订阅函数 subscribeTopicChipStatus');
  assert.equal(typeof mod.getTopicChipStatus, 'function', '需导出按话题 key 读取函数 getTopicChipStatus');

  mod.syncTopicStatusIndex([
    { key: 'k1', state: '在做', harness_title: 'Claude' },
    { key: 'k2', state: '做完', harness_title: 'Codex' },
  ]);
  assert.deepEqual(mod.getTopicChipStatus('k1'), { cls: ' run', harnessTitle: 'Claude' });

  let k1Hits = 0;
  let k2Hits = 0;
  const off1 = mod.subscribeTopicChipStatus('k1', () => { k1Hits += 1; });
  const off2 = mod.subscribeTopicChipStatus('k2', () => { k2Hits += 1; });

  // 仅 k2 变化、k1 对象换新但状态与 harness_title 不变：绝不通知 k1
  mod.syncTopicStatusIndex([
    { key: 'k1', state: '在做', harness_title: 'Claude' },
    { key: 'k2', state: '等你', harness_title: 'Codex' },
  ]);
  assert.equal(k1Hits, 0, '无关话题刷新不得触发未变化话题的订阅回调');
  assert.equal(k2Hits, 1, '状态变化的话题应收到通知');
  assert.deepEqual(mod.getTopicChipStatus('k2'), { cls: ' wait', harnessTitle: 'Codex' });

  off1();
  off2();
});

test('Conversation 消除管家/无题负责人冗余 useTurns 双发，清理内联 props 击穿并复用 topicMap', () => {
  const conv = readSrc('cv/Conversation.tsx');
  assert.doesNotMatch(
    conv,
    /useTurns\(topicKey,\s*!room\s*\|\|\s*!!room\.lead\s*\|\|\s*isPureButlerRoom\)/u,
    '纯管家与无待答问题的负责人页不得无条件双发 useTurns',
  );
  assert.doesNotMatch(
    conv,
    /onAnswerHere=\{askingLeadKey \? \(\) => scrollPaneToQuestion/u,
    'ActRow/ActCluster 不得传内联箭头 onAnswerHere 击穿 memo',
  );
  assert.doesNotMatch(
    conv,
    /onEditResend=\{(?:topic|room|plain)StoppedRecall \? \(\) => fillRecallToComposer/u,
    'ChatRound/AgentTurn 不得传内联箭头 onEditResend 击穿 memo',
  );
  assert.doesNotMatch(
    conv,
    /replyAction=\{isActivityRoom \? \{ label: replyLabel, onClick: quoteFn\(rt\) \} : undefined\}/u,
    '全部动态 AgentTurn 不得每帧新建 replyAction 对象字面量击穿 memo',
  );
  assert.doesNotMatch(
    conv,
    /onJump=\{\(seq: number, tk\?: string\) => setJump/u,
    'JumpRail 不得接收内联 onJump 回调',
  );
  assert.doesNotMatch(
    conv,
    /const turnTopic = \(key: string\): SnapshotTopic \| undefined => snap\?\.topics\.find\(/u,
    'turnTopic 应直接 O(1) 查 topicMap 而非每次线性扫描 snap.topics',
  );
  assert.match(conv, /syncTopicStatusIndex\(/u, 'Conversation 应同步轻量话题状态索引供 TurnAttachments 查询');

  const chatTurn = readSrc('cv/chatTurn.tsx');
  assert.match(chatTurn, /const processEntry = useMemo\(/u, 'AgentTurn 传给 AnswerFoot 的 processEntry 须 useMemo 稳定引用');
  assert.match(chatTurn, /className=\{`msg\$\{live \? ' is-live' : ''\}/u, '运行中回答 .msg 标 is-live');
  assert.match(chatTurn, /useTick\(live \? 1000 : 0\)/u, '历史回答轮次应传 0 停用时钟订阅');
});

test('Waterfall 每秒 tick 复用历史已完成 StepRow 对象引用，非运行态不启定时', () => {
  const wf = readSrc('cv/Waterfall.tsx');
  assert.match(wf, /useTick\(live \? 1000 : 0\)/u, '已完成过程流不应挂载 3600000ms 计时器');
  assert.match(wf, /streaming=\{isLiveChapter\}/u, '运行中流式章节应把 streaming 传给 Md');

  const mod = loadTsx('cv/Waterfall.tsx', {
    react: {
      default: { memo: (c) => c, createElement: () => null },
      memo: (c) => c,
      createElement: () => null,
      useCallback: (f) => f,
      useEffect: () => {},
      useLayoutEffect: () => {},
      useMemo: (f) => f(),
      useRef: (v) => ({ current: v }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
  });
  assert.equal(typeof mod.stabilizeProcessModel, 'function', '需导出 stabilizeProcessModel 复用历史步骤项引用');

  const doneStep = { id: 's1', kind: 'read', label: '读取文件：a.ts', started_at: 10, ended_at: 12, status: 'done' };
  const liveStep = { id: 's2', kind: 'command', label: '执行命令：test', started_at: 12, ended_at: null, status: 'running' };
  const makeModel = (now) => {
    const item1 = { step: doneStep, key: 's1', index: 1, parts: { name: 'a.ts', tag: '', verb: '读取文件', more: '' }, dur: 2, running: false, slow: false, failed: false };
    const item2 = { step: liveStep, key: 's2', index: 2, parts: { name: 'test', tag: '', verb: '执行命令', more: '' }, dur: now - 12, running: true, slow: false, failed: false };
    return {
      mode: 'narrative',
      chapters: [{ id: 'c1', at: 10, text: '查代码中', steps: [item1, item2], toolSec: 2 + (now - 12), slowestSec: now - 12, hasRunning: true, hasSlow: false, hasFailed: false }],
      steps: [item1, item2],
      totalSteps: 2,
      shownSteps: 2,
      truncated: false,
      totalSec: now - 10,
      toolSec: 2 + (now - 12),
      thinkSec: 0,
      maxStepDur: Math.max(2, now - 12),
      slowCount: 0,
      hasRunningStep: true,
    };
  };

  const cache = new Map();
  const m1 = mod.stabilizeProcessModel(makeModel(20), cache);
  const m2 = mod.stabilizeProcessModel(makeModel(21), cache);
  assert.equal(m2.steps[0], m1.steps[0], '已完成步骤在下一秒 tick 必须严格复用同一对象引用');
  assert.equal(m2.chapters[0].steps[0], m1.chapters[0].steps[0], '章节内已完成步骤同样复用同一引用');
  assert.notEqual(m2.steps[1], m1.steps[1], '运行中步骤耗时推进时应更新对象');
  assert.equal(m2.steps[1].dur, 9);
});

test('useTick 改为全局分桶共享时钟且取消挂载即同步 setN', () => {
  const src = readSrc('cv/ui.tsx');
  assert.match(src, /if \(!live\) return undefined;/u, '保活隐藏态仍须停表');
  assert.doesNotMatch(src, /if \(!live\) return undefined;\s*\n\s*setN\(Date\.now\(\) \/ 1000\);/u, '挂载首次激活不得立刻同步 setN 诱发全量二次渲染');

  const intervals = new Map();
  let nextId = 1;
  let cleared = 0;
  const origWin = globalThis.window;
  globalThis.window = {
    setInterval: (fn, ms) => {
      const id = nextId++;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval: (id) => {
      if (intervals.delete(id)) cleared += 1;
    },
  };
  try {
    const mod = loadTsx('cv/ui.tsx', {
      react: {
        default: {},
        useEffect: () => {},
        useId: () => 'id',
        useRef: (v) => ({ current: v }),
        useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
      },
      '@client/src/lib/keepAlive': { usePaneActive: () => true },
      './look.gen': { STATES: {} },
    });
    assert.equal(typeof mod.subscribeTickBucket, 'function', '需导出 subscribeTickBucket');
    assert.equal(typeof mod.activeTickBucketCount, 'function', '需导出 activeTickBucketCount');

    const seen = [];
    const offs = [];
    for (let i = 0; i < 30; i += 1) {
      offs.push(mod.subscribeTickBucket(1000, (t) => seen.push(t)));
    }
    const off60 = mod.subscribeTickBucket(60000, () => {});
    const offZero = mod.subscribeTickBucket(0, () => {});
    assert.equal(intervals.size, 2, '30 个 1000ms 与 1 个 60000ms 订阅应只创建 2 个定时器，ms=0 不建定时器');
    assert.equal(mod.activeTickBucketCount(), 2);

    // 触发 1000ms 桶：30 个订阅收到同一个 tick 时刻
    const [entry1000] = [...intervals.values()].filter((x) => x.ms === 1000);
    entry1000.fn();
    assert.equal(seen.length, 30);
    assert.equal(new Set(seen).size, 1, '同桶订阅应在同一 tick 收到一致的时间戳');

    for (const off of offs) off();
    off60();
    offZero();
    assert.equal(intervals.size, 0, '全部退订后所有分桶定时器须清理归零');
    assert.equal(cleared, 2);
    assert.equal(mod.activeTickBucketCount(), 0);
  } finally {
    globalThis.window = origWin;
  }
});

test('useConvRoute @ 联想态下沉不触发 Conversation 重渲染且 setMentionEnv 带依赖数组', () => {
  const src = readSrc('cv/useConvRoute.tsx');
  assert.doesNotMatch(src, /const \[trigger, setTrigger\] = useState<Trigger \| null>\(null\)/u, 'trigger 不应留在 useConvRoute 顶层 useState');
  assert.doesNotMatch(src, /const \[active, setActive\] = useState<number>\(0\)/u, 'active 不应留在 useConvRoute 顶层 useState');
  assert.match(src, /MentionRouteTop/u, '应由独立下沉子组件订阅 @ 联想状态');
  assert.doesNotMatch(src, /setMentionEnv\([\s\S]{0,200}return undefined;\s*\n\s*\}\);/u, 'setMentionEnv 的 useEffect 不得缺少依赖数组');
});

test('Md 流式按闭合块切分与不污染全局 LRU、容器级共享 ExcerptFloat、CodeBody 暂缓 lowlight 与缓存 toReact', () => {
  const mdSrc = readSrc('cv/Md.tsx');
  assert.doesNotMatch(mdSrc, /p:\s*\(\{ children \}/u, 'Md 不得为每个 <p> 挂载独立 ExcerptBlock 包装组件');
  assert.doesNotMatch(mdSrc, /h1:\s*\(\{ children \}/u, 'Md 不得为每个 <h1>-<h4> 挂载独立 ExcerptBlock 包装组件');
  assert.match(mdSrc, /export const ExcerptFloat\b/u, 'Md 需导出容器级委托单共享悬停浮标 ExcerptFloat');
  assert.match(mdSrc, /streaming\?: boolean/u, 'Md 需支持 streaming 属性');

  const richSrc = readSrc('cv/RichBody.tsx');
  assert.match(richSrc, /MdStreamingCtx/u, 'RichBody 需导出流式上下文以在流式末块暂缓 lowlight');
  assert.match(richSrc, /useMemo\(\(\) => \(tree \? toReact\(tree, 'root'\) : null\), \[tree\]\)/u, 'CodeBody 需对 toReact(tree) 加 useMemo');

  const tableSrc = readSrc('cv/MdTable.tsx');
  assert.match(tableSrc, /export const MdTable\b[\s\S]{0,80}React\.memo/u, 'MdTable 须包 React.memo');

  const mod = loadTsx('cv/Md.tsx', {
    react: {
      default: { memo: (c) => c },
      memo: (c) => c,
      useContext: () => null,
      useEffect: () => {},
      useMemo: (f) => f(),
      useRef: (v) => ({ current: v }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
    '@client/src/lib/lru': { Lru: class Lru { constructor() {} get() {} set() {} } },
    './RichBody': { CodeBlock: () => null, RichBody: () => null, MdStreamingCtx: { Provider: () => null } },
  });
  assert.equal(typeof mod.splitStableMarkdownBlocks, 'function', '需导出纯函数 splitStableMarkdownBlocks');

  // 1. 多段普通文本：前序已闭合块进 stable，末段进 tail
  const s1 = mod.splitStableMarkdownBlocks('第一段内容。\n\n第二段内容。\n\n正在输出的第三段');
  assert.deepEqual(s1.stable, ['第一段内容。', '第二段内容。']);
  assert.equal(s1.tail, '正在输出的第三段');

  // 2. 未闭合围栏代码块：内部含空行不得被截断
  const openFence = '前导说明。\n\n```ts\nconst a = 1;\n\nconst b = 2;';
  const s2 = mod.splitStableMarkdownBlocks(openFence);
  assert.deepEqual(s2.stable, ['前导说明。']);
  assert.equal(s2.tail, '```ts\nconst a = 1;\n\nconst b = 2;');

  // 3. 已闭合围栏代码块后接新段落：代码块整体归入 stable
  const closedFence = '```ts\nconst a = 1;\n\nconst b = 2;\n```\n\n收尾总结';
  const s3 = mod.splitStableMarkdownBlocks(closedFence);
  assert.deepEqual(s3.stable, ['```ts\nconst a = 1;\n\nconst b = 2;\n```']);
  assert.equal(s3.tail, '收尾总结');

  // 4. 未闭合 <details> 折叠块内部空行不得截断
  const openDetails = '第一段\n\n<details>\n<summary>展开</summary>\n\n内部详情仍在输出';
  const s4 = mod.splitStableMarkdownBlocks(openDetails);
  assert.deepEqual(s4.stable, ['第一段']);
  assert.equal(s4.tail, '<details>\n<summary>展开</summary>\n\n内部详情仍在输出');

  // 5. 含引用链接定义时保守不拆块，保证解析一致
  const refLinks = '看 [文档][doc]\n\n[doc]: https://example.com';
  const s5 = mod.splitStableMarkdownBlocks(refLinks);
  assert.deepEqual(s5.stable, []);
  assert.equal(s5.tail, refLinks);
});

test('JumpRail 缓存位置表并用 scrollTop 二分查找，滚动零 getBoundingClientRect', () => {
  const src = readSrc('cv/JumpRail.tsx');
  assert.match(src, /export const JumpRail\b[\s\S]{0,240}= React\.memo\(/u, 'JumpRail 应包 React.memo');
  assert.match(src, /export function activeIndexFromPositions\(/u, 'JumpRail 需导出二分查找函数 activeIndexFromPositions');
  assert.doesNotMatch(src, /onFeedScroll[\s\S]{0,160}getBoundingClientRect/u, '滚动监听回调不得调用 getBoundingClientRect');

  const mod = loadTsx('cv/JumpRail.tsx', {
    react: {
      default: { memo: (c) => c },
      memo: (c) => c,
      useCallback: (f) => f,
      useEffect: () => {},
      useLayoutEffect: () => {},
      useRef: (v) => ({ current: v }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
  });
  const positions = Array.from({ length: 1000 }, (_, i) => ({ index: i, top: i * 100 }));
  // 基准线 = 2000 + 800 * 0.5 = 2400 -> index 24
  assert.equal(mod.activeIndexFromPositions(positions, 1000, { top: 2000, client: 800, height: 100000 }), 24);
  // 基准线 2450 落在 2400 与 2500 之间 -> index 24
  assert.equal(mod.activeIndexFromPositions(positions, 1000, { top: 2050, client: 800, height: 100000 }), 24);
  // 贴底 -> 最后一条
  assert.equal(mod.activeIndexFromPositions(positions, 1000, { top: 99200, client: 800, height: 100000 }), 999);
  // 高于首项 -> 首项
  assert.equal(mod.activeIndexFromPositions([{ index: 5, top: 600 }, { index: 6, top: 900 }], 10, { top: 0, client: 400, height: 2000 }), 5);
  // 空位置表 -> totalMarks - 1
  assert.equal(mod.activeIndexFromPositions([], 10, { top: 0, client: 400, height: 2000 }), 9);
});

test('useFeedScroll 去流式期同步强测改 IntersectionObserver', () => {
  const src = readSrc('cv/useFeedScroll.ts');
  assert.match(src, /new IntersectionObserver\(/u, 'useFeedScroll 需使用 IntersectionObserver 监测问题卡/过程卡/未读线');
  assert.doesNotMatch(
    src,
    /useLayoutEffect\(\(\) => \{\s*pull\(\);\s*syncLatest\(\);[\s\S]{0,120}\}, \[signal\]\)/u,
    '流式 signal 的 useLayoutEffect 不得同步调 syncLatest 强测布局',
  );
});

test('HScroll 改模块级单共享 ResizeObserver 且同帧读写分离批处理', () => {
  const src = readSrc('cv/m/HScroll.tsx');
  assert.doesNotMatch(src, /useEffect\([\s\S]{0,400}new ResizeObserver\(schedule\)/u, 'HScroll 不得每个实例独立 new ResizeObserver');

  let roCreated = 0;
  let roDisconnected = 0;
  const observed = new Set();
  let lastCb = null;
  const rafQueue = [];
  const origRO = globalThis.ResizeObserver;
  const origWin = globalThis.window;
  globalThis.ResizeObserver = class FakeRO {
    constructor(cb) {
      roCreated += 1;
      lastCb = cb;
    }
    observe(el) { observed.add(el); }
    unobserve(el) { observed.delete(el); }
    disconnect() {
      roDisconnected += 1;
      observed.clear();
    }
  };
  globalThis.window = {
    requestAnimationFrame: (fn) => {
      rafQueue.push(fn);
      return rafQueue.length;
    },
    cancelAnimationFrame: () => {},
  };
  try {
    const mod = loadTsx('cv/m/HScroll.tsx', {
      react: {
        default: { memo: (c) => c },
        memo: (c) => c,
        useCallback: (f) => f,
        useEffect: () => {},
        useRef: (v) => ({ current: v }),
      },
      './gesture': {
        hscrollFade: (left, client, scroll) => ({ start: left > 1, end: left + client < scroll - 1 }),
      },
    });
    assert.equal(typeof mod.observeHScroll, 'function', '需导出 observeHScroll 共享观测器注册入口');
    assert.equal(typeof mod.hscrollObserverCount, 'function', '需导出 hscrollObserverCount');

    const hosts = [];
    const offs = [];
    for (let i = 0; i < 20; i += 1) {
      const child = { tagName: 'TABLE' };
      const host = {
        isConnected: true,
        scrollLeft: i % 2 === 0 ? 0 : 20,
        clientWidth: 300,
        scrollWidth: 600,
        firstElementChild: child,
        dataset: {},
      };
      hosts.push(host);
      offs.push(mod.observeHScroll(host));
    }
    assert.equal(roCreated, 1, '20 个 HScroll 实例只能创建 1 个共享 ResizeObserver');
    assert.equal(mod.hscrollObserverCount(), 1);
    assert.equal(observed.size, 40, '每个容器及其首子元素均被单共享观测器接管');

    // 触发一次 RO 回调并在单 rAF 批处理里刷新 data-fade
    lastCb(hosts.map((target) => ({ target })));
    while (rafQueue.length) rafQueue.shift()();
    assert.equal(hosts[0].dataset.fade, 'end');
    assert.equal(hosts[1].dataset.fade, 'start end');

    for (const off of offs) off();
    assert.equal(roDisconnected, 1, '全部 HScroll 卸载后应自动 disconnect 共享观测器');
    assert.equal(mod.hscrollObserverCount(), 0);
  } finally {
    globalThis.ResizeObserver = origRO;
    globalThis.window = origWin;
  }
});

test('useFeedWindow 补滑窗回底裁剪、virtual.tsx 消除无依赖 useLayoutEffect、对话区条目不用 content-visibility', () => {
  const fwMod = loadTsx('cv/useFeedWindow.ts', {
    react: {
      default: {},
      useCallback: (f) => f,
      useEffect: () => {},
      useLayoutEffect: () => {},
      useMemo: (f) => f(),
      useRef: (v) => ({ current: v }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
    './topicSlot': {
      AUTO_CHAIN_MAX: 3,
      AUTO_LOAD_TOP_PX: 280,
      computeFeedStart: (len, win, lineIdx) => Math.max(0, Math.min(len - win, lineIdx >= 0 ? lineIdx - 2 : Infinity)),
      shouldAutoLoadOlder: () => false,
    },
    './scrollFollow': {
      NEAR_BOTTOM: 80,
      distance: (m) => Math.max(0, m.height - m.top - m.client),
    },
  });
  assert.equal(typeof fwMod.shouldTrimFeedWindow, 'function', 'useFeedWindow 需导出回底裁剪判定纯函数 shouldTrimFeedWindow');
  assert.equal(
    fwMod.shouldTrimFeedWindow({
      paneActive: true,
      hold: false,
      loaded: true,
      restored: true,
      fetchingOlder: false,
      hasPendingJump: false,
      follow: true,
      homing: false,
      distanceToBottom: 10,
      groupsLen: 120,
      start: 0,
      baseWin: 24,
      trimAbove: 40,
      lineIdx: -1,
    }),
    true,
    '回到最底部且已挂超过阈值时应触发回底裁剪',
  );
  assert.equal(
    fwMod.shouldTrimFeedWindow({
      paneActive: true,
      hold: false,
      loaded: true,
      restored: true,
      fetchingOlder: false,
      hasPendingJump: false,
      follow: false,
      homing: false,
      distanceToBottom: 500,
      groupsLen: 120,
      start: 0,
      baseWin: 24,
      trimAbove: 40,
      lineIdx: -1,
    }),
    false,
    '用户在上翻历史时绝不能裁剪',
  );
  assert.equal(
    fwMod.shouldTrimFeedWindow({
      paneActive: true,
      hold: false,
      loaded: true,
      restored: true,
      fetchingOlder: false,
      hasPendingJump: false,
      follow: true,
      homing: false,
      distanceToBottom: 0,
      groupsLen: 120,
      start: 0,
      baseWin: 24,
      trimAbove: 40,
      lineIdx: 1,
    }),
    false,
    '裁剪会丢掉上方未读分界线时不得裁剪',
  );

  const vr = readSrc('lib/virtual.tsx');
  assert.doesNotMatch(vr, /useLayoutEffect\(watch\);/u, 'VirtualRows 不得使用无依赖数组 useLayoutEffect(watch)');
  assert.match(vr, /MutationObserver/u, 'VirtualRows 应以直接子元素 MutationObserver 接管增删组后的重测');

  // 对话区是嵌套滚动区：WebKit（iOS Safari、飞书 iPhone 内置浏览器）等一轮露进视口才画，占位 180px 画出来几百上千像素，
  // 往上滑每露出一轮就整块跳一次（T1949）。DOM 的量由末屏窗口管，全站所有 cv/**/*.css 均不得对 .feed 条目设 content-visibility
  const cssFiles = fs.readdirSync(CV, { recursive: true }).filter((f) => f.endsWith('.css'));
  assert.ok(cssFiles.length > 0, 'cv/ 下应存在样式表');
  for (const rel of cssFiles) {
    const cssText = fs.readFileSync(path.join(CV, rel), 'utf8');
    assert.doesNotMatch(
      cssText,
      /\.feed\s+\.(?:msg|um|act-row|act|act-cl)\b[^{]*\{[^}]*content-visibility/u,
      `cv/${rel} 对话区条目不得再用 content-visibility: auto`,
    );
  }
});
