// W50 UI-B5 单测：长对话 conv-perf-d（Md 闭合块流式分段、分桶时钟、AnswerFoot 脱钩稳态、
// Waterfall/ProcessTimeline 稳态引用与完成轮 2.6s 自动折叠、共享 ResizeObserver、feedWindow 滑窗、
// UP-13 展开态跨滑窗保活、A3 JumpRail 长话题衔接）、200ms 延迟静态骨架屏（妙搭 + selfhost + 6 主题底色）、
// syncMeta 拆元信息与自适应退避轮询（上限 + 交互秒回最快档）。
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/ui-b5-perf-skeleton-poll.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readClient = (rel) => readFileSync(join(ROOT, 'client', rel), 'utf8');
const readCv = (name) => readFileSync(join(ROOT, 'client', 'src', 'cv', name), 'utf8');

function transpileExports(relFromClientSrc, mocks = {}) {
  const fullPath = join(ROOT, 'client', 'src', relFromClientSrc);
  assert.ok(existsSync(fullPath), `缺少文件 client/src/${relFromClientSrc}`);
  const src = readFileSync(fullPath, 'utf8');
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
    if (id in mocks) return mocks[id];
    if (id.endsWith('.css')) return {};
    if (id === 'react') {
      const React = {
        memo: (x) => x,
        createContext: (v) => ({ Provider: () => null, _v: v }),
        useContext: (c) => c?._v,
        createElement: () => null,
        Fragment: Symbol('Fragment'),
        useCallback: (fn) => fn,
        useEffect: () => {},
        useLayoutEffect: () => {},
        useMemo: (fn) => fn(),
        useRef: (v) => ({ current: v }),
        useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
        useSyncExternalStore: (_sub, snap) => snap(),
      };
      return { __esModule: true, default: React, ...React };
    }
    if (id === 'lucide-react') return new Proxy({}, { get: () => () => null });
    if (id === 'sonner') return { toast: { error: () => {}, success: () => {}, message: () => {} } };
    if (id === 'react-markdown') return { defaultUrlTransform: (u) => u };
    if (id === 'react-router-dom') return { Link: () => null };
    return {};
  };
  new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
  return mod.exports;
}

function fakeClockEnv() {
  let now = 0;
  let hidden = false;
  const timers = new Map();
  let next = 1;
  const setCalls = [];
  return {
    env: {
      now: () => now,
      setInterval: (fn, ms) => {
        const id = next++;
        setCalls.push(ms);
        timers.set(id, { fn, ms, due: now + ms });
        return id;
      },
      clearInterval: (id) => timers.delete(id),
      hidden: () => hidden,
    },
    advance(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers.values()].sort((a, b) => a.due - b.due)[0];
        if (!due || due.due > end) break;
        now = due.due;
        due.due += due.ms;
        due.fn();
      }
      now = end;
    },
    setHidden(v) { hidden = v; },
    count: () => timers.size,
    setCalls,
  };
}

test('UI-B5 #1 Md.tsx：闭合块流式分段（保围栏/表格/<details>/引用定义/缩进续行与 T292 remarkHtmlBr）', () => {
  const mdMod = transpileExports('cv/Md.tsx', {
    '@/components/ui/markdown': { Markdown: () => null },
    '@client/src/hooks/use-workbench': { useTopicKeyByNumber: () => new Map() },
    './filePreview': { openFilePreview: () => {}, parseLocalHref: () => null, parseLocalTextPath: () => null },
    './highlight': { useHighlight: () => null },
    './MdTable': { MdTable: () => null },
  });
  assert.equal(typeof mdMod.splitStableMarkdownBlocks, 'function', 'Md.tsx 须导出 splitStableMarkdownBlocks');
  assert.equal(typeof mdMod.STREAM_THROTTLE_MS, 'number', 'Md.tsx 须导出 STREAM_THROTTLE_MS');

  // 1) 普通段落 + 闭合表格（含 T292 <br> 与行内 code）+ 闭合代码块 + 未闭合尾块
  const body = [
    '第一段说明。',
    '',
    '| 列A | 列B |',
    '| --- | --- |',
    '| `code_wrap_test` | 第一行<br>第二行 |',
    '',
    '```ts',
    'const x = 1;',
    '```',
    '',
    '正在流式输出的尾部内容',
  ].join('\n');
  const split = mdMod.splitStableMarkdownBlocks(body);
  assert.equal(split.stable.length, 3, '前 3 个闭合块应拆进 stable');
  assert.equal(split.stable[0], '第一段说明。');
  assert.ok(split.stable[1].includes('| `code_wrap_test` | 第一行<br>第二行 |'), 'T292 表格整块保留不拆裂');
  assert.ok(split.stable[2].includes('```ts') && split.stable[2].includes('```'), '闭合代码块整块进入 stable');
  assert.equal(split.tail.trim(), '正在流式输出的尾部内容');

  // 2) 未闭合围栏代码块不得在内部空行切分
  const openFence = '前导段\n\n```js\nconst a = 1;\n\nconst b = 2;';
  const splitOpen = mdMod.splitStableMarkdownBlocks(openFence);
  assert.deepEqual(splitOpen.stable, ['前导段']);
  assert.ok(splitOpen.tail.includes('const a = 1;\n\nconst b = 2;'), '未闭合代码围栏内空行不得切分');

  // 3) <details> 内部空行不得切分
  const inDetails = '开头\n\n<details>\n<summary>展开</summary>\n\n内部段落\n</details>\n\n结尾';
  const splitDetails = mdMod.splitStableMarkdownBlocks(inDetails);
  assert.equal(splitDetails.stable.length, 2);
  assert.ok(splitDetails.stable[1].includes('<details>') && splitDetails.stable[1].includes('</details>'));
  assert.equal(splitDetails.tail.trim(), '结尾');

  // 4) 引用链接定义保守退化不拆块
  const withRef = '看这里 [链接][1]\n\n另一段\n\n[1]: https://example.com';
  const splitRef = mdMod.splitStableMarkdownBlocks(withRef);
  assert.deepEqual(splitRef.stable, []);
  assert.equal(splitRef.tail, withRef);

  // 5) 缩进续行不切断列表项
  const listWithSub = '- 第一项\n\n  续行段落\n\n下一段';
  const splitList = mdMod.splitStableMarkdownBlocks(listWithSub);
  assert.equal(splitList.stable.length, 1);
  assert.ok(splitList.stable[0].includes('续行段落'));
  assert.equal(splitList.tail.trim(), '下一段');

  // 6) 源码护栏：streaming prop、memo 块与 Markdown（内置 remarkHtmlBr）
  const src = readCv('Md.tsx');
  assert.match(src, /streaming\?: boolean/u);
  assert.match(src, /React\.memo\(MdBlock/u);
  assert.match(src, /<Markdown\b/u);
});

test('UI-B5 #2 tick.ts：分桶共享时钟（ms<=0 零订阅、慢桶自适应步长、同桶共享且全局至多 1 个主计时器）', async () => {
  const tickMod = await import('../client/src/cv/tick.ts');
  const f = fakeClockEnv();
  const t = tickMod.makeTicker(f.env);
  assert.equal(typeof t.buckets, 'function', 'Ticker 须导出 buckets() 供核查分桶数');

  // ms <= 0 或非有限数不建桶、不开计时器（已结束轮次零时钟开销）
  const offZero = t.subscribe(0, () => {});
  const offNeg = t.subscribe(-500, () => {});
  const offInf = t.subscribe(Number.POSITIVE_INFINITY, () => {});
  assert.equal(f.count(), 0);
  assert.equal(t.buckets(), 0);
  offZero();
  offNeg();
  offInf();

  // 仅有慢桶（30s + 60s）时，主计时器步长应为 30000ms 而非每秒空醒
  let slow30 = 0;
  let slow60 = 0;
  const off30 = t.subscribe(30000, () => { slow30 += 1; });
  const off60 = t.subscribe(60000, () => { slow60 += 1; });
  assert.equal(f.count(), 1);
  assert.equal(t.buckets(), 2);
  assert.equal(f.setCalls[f.setCalls.length - 1], 30000, '仅有 30s/60s 桶时应按 30s 步长而非 1s 空转');
  f.advance(60000);
  assert.equal(slow30, 2);
  assert.equal(slow60, 1);

  // 100 个同间隔 1000ms 订阅共享同一个桶与同一个主计时器，且动态升频到 1000ms
  let fastCount = 0;
  const fastOffs = Array.from({ length: 100 }, () => t.subscribe(1000, () => { fastCount += 1; }));
  assert.equal(f.count(), 1);
  assert.equal(t.buckets(), 3);
  assert.equal(f.setCalls[f.setCalls.length - 1], 1000);
  f.advance(2000);
  assert.equal(fastCount, 200);

  // 退订全部 1000ms 后自动降回 30000ms 慢步长
  fastOffs.forEach((off) => off());
  assert.equal(f.count(), 1);
  assert.equal(t.buckets(), 2);
  assert.equal(f.setCalls[f.setCalls.length - 1], 30000);

  off30();
  off60();
  assert.equal(f.count(), 0);
  assert.equal(t.buckets(), 0);

  // Waterfall 与 ProcessTimeline 非运行态传 0（不再传 3600000 占订阅）
  assert.match(readCv('Waterfall.tsx'), /useTick\(live \? 1000 : 0\)/u);
  assert.match(readCv('ProcessTimeline.tsx'), /useTick\(live \? 1000 : 0\)/u);
});

test('UI-B5 #3 AnswerFoot.tsx：脱离 useSnapshot、React.memo 包装与按 topicKey 细粒度状态索引', () => {
  const src = readCv('AnswerFoot.tsx');
  assert.doesNotMatch(src, /useSnapshot/u, 'AnswerFoot 不得订阅整份 useSnapshot');
  assert.match(src, /React\.memo\(/u, 'AnswerFoot 须 React.memo 避免无关重绘');

  const mod = transpileExports('cv/AnswerFoot.tsx', {
    './lib': { fmtDur: (s) => `${s}s`, fmtTok: (n) => String(n), turnStats: () => null },
    './v34': { criteriaSummary: () => ({ text: '', unmet: 0 }), deliveryBits: () => [] },
  });
  assert.equal(typeof mod.syncTopicStatusIndex, 'function');
  assert.equal(typeof mod.getTopicStatus, 'function');
  assert.equal(typeof mod.subscribeTopicStatus, 'function');
  assert.equal(typeof mod.resetTopicStatusIndex, 'function');

  mod.resetTopicStatusIndex();
  let t1Hits = 0;
  let t2Hits = 0;
  const un1 = mod.subscribeTopicStatus('t1', () => { t1Hits += 1; });
  const un2 = mod.subscribeTopicStatus('t2', () => { t2Hits += 1; });

  mod.syncTopicStatusIndex([
    { key: 't1', tone: 'running', state: '在做', harness: 'codex' },
    { key: 't2', tone: 'done', state: '做完', harness: 'claude' },
  ]);
  assert.equal(t1Hits, 1);
  assert.equal(t2Hits, 1);
  assert.equal(mod.getTopicStatus('t1')?.cls, ' run');
  assert.equal(mod.getTopicStatus('t2')?.cls, '');

  // t1 状态未变、仅 t2 变为 waiting：只通知 t2，t1 零重绘
  mod.syncTopicStatusIndex([
    { key: 't1', tone: 'running', state: '在做', harness: 'codex' },
    { key: 't2', tone: 'waiting', state: '等你', harness: 'claude' },
  ]);
  assert.equal(t1Hits, 1, '未变化的话题不得触发通知');
  assert.equal(t2Hits, 2);
  assert.equal(mod.getTopicStatus('t2')?.cls, ' wait');

  un1();
  un2();
  mod.resetTopicStatusIndex();
});

test('UI-B5 #4 processFold / Waterfall / ProcessTimeline：完成轮 2.6s 自动折叠（停/报错绝不折叠）与稳态引用', async () => {
  const pf = await import('../client/src/cv/processFold.ts');
  assert.equal(pf.AUTO_FOLD_MS, 2600, '完成轮自动折叠延迟必须为 2600ms');
  assert.equal(typeof pf.isAutoFoldEligibleStatus, 'function');
  assert.equal(typeof pf.shouldScheduleAutoFold, 'function');

  // 仅 completed 允许自动折叠；stopped / failed / interrupted / running / undefined 一律禁止
  assert.equal(pf.isAutoFoldEligibleStatus('completed'), true);
  for (const blocked of ['stopped', 'failed', 'interrupted', 'running', 'waiting', '', undefined]) {
    assert.equal(pf.isAutoFoldEligibleStatus(blocked), false, `status=${String(blocked)} 不允许自动折叠`);
  }

  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'completed', hasOpenContent: true }),
    true,
  );
  // 手动停止或报错轮绝不自动折叠
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'stopped', hasOpenContent: true }),
    false,
  );
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'failed', hasOpenContent: true }),
    false,
  );
  // 存在失败步骤、用户手动锁定、未展开内容、或减弱动效均不自动折叠
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'completed', hasOpenContent: true, hasFailedStep: true }),
    false,
  );
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'completed', hasOpenContent: true, userLocked: true }),
    false,
  );
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'completed', hasOpenContent: false }),
    false,
  );
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'completed', hasOpenContent: true, reducedMotion: true }),
    false,
  );

  // Waterfall 稳态引用：已完成步骤跨帧保持相同 Row 对象引用
  const wf = transpileExports('cv/Waterfall.tsx', {
    './lib': { fmtShort: (s) => `${s}s`, STEP_CLS: { read: 'read', command: 'bash' } },
    './ui': { useTick: () => 200 },
  });
  assert.equal(typeof wf.stabilizeWaterfallRows, 'function');
  const s1 = { id: 's1', kind: 'read', label: '读取文件：a.ts', started_at: 100, ended_at: 102, status: 'done' };
  const s2 = { id: 's2', kind: 'command', label: '执行命令：test', started_at: 102, ended_at: null, status: 'running' };
  const cache = new Map();
  const rows1 = wf.stabilizeWaterfallRows([s1, s2], 100, 110, cache);
  const rows2 = wf.stabilizeWaterfallRows([s1, s2], 100, 111, cache);
  assert.equal(rows2[0], rows1[0], '已完成步骤 Row 对象引用必须跨 tick 保持不变');
  assert.notEqual(rows2[1], rows1[1], '仍在跑的步骤应随时间更新');

  // ProcessTimeline 稳态引用 + 2.6s 自动折叠接线
  const pt = transpileExports('cv/ProcessTimeline.tsx', {
    './Md': { Md: () => null },
    './lib': { fmtDur: (s) => `${s}s`, fmtShort: (s) => `${s}s`, STEP_VERB: { read: '读' } },
    './processFold': pf,
    './Waterfall': { stepParts: wf.stepParts },
    './ui': { useTick: () => 200 },
  });
  assert.equal(typeof pt.stabilizeNarrativeGroups, 'function');
  const gCache = new Map();
  const g1 = pt.stabilizeNarrativeGroups([s1], [], '', gCache);
  const g2 = pt.stabilizeNarrativeGroups([s1], [], '', gCache);
  assert.equal(g2[0], g1[0], '未变化的 NarrativeGroup 必须复用原引用');

  const ptSrc = readCv('ProcessTimeline.tsx');
  assert.match(ptSrc, /AUTO_FOLD_MS/u);
  assert.match(ptSrc, /shouldScheduleAutoFold/u);
  assert.match(ptSrc, /streaming=\{live && isLast\}/u, 'ProcessTimeline 流式末块应开启 Md streaming 分段');
});

test('UI-B5 #5 feedWindow.ts：整条消息滑窗、共享 ResizeObserver、UP-13 展开态跨滑窗保活与 JumpRail 衔接', async () => {
  const fw = await import('../client/src/cv/feedWindow.ts');
  assert.equal(typeof fw.computeFeedWindow, 'function');
  assert.equal(typeof fw.createExpandedReplyStore, 'function');
  assert.equal(typeof fw.observeResize, 'function');
  assert.equal(typeof fw.sharedResizeObserverCount, 'function');

  // 1) 500 条消息长话题滑窗：限制挂载数量并精确计算上下 spacer
  const keys = Array.from({ length: 500 }, (_, i) => `g-${i}`);
  const heights = new Map(keys.map((k, i) => [k, 160 + (i % 5) * 20]));

  // 底部视角
  const totalH = keys.reduce((acc, k) => acc + heights.get(k), 0);
  const winBottom = fw.computeFeedWindow({
    keys,
    heights,
    scrollTop: totalH - 900,
    viewportHeight: 900,
    desktop: true,
    followBottom: true,
  });
  assert.equal(winBottom.end, 500);
  assert.ok(winBottom.end - winBottom.start <= 45, `桌面滑窗应限制挂载数量，实得 ${winBottom.end - winBottom.start}`);
  assert.ok(winBottom.topSpacerPx > 50000, '顶部 spacer 应撑起未挂载消息高度');
  assert.equal(winBottom.bottomSpacerPx, 0);

  // JumpRail 跳转到第 12 条 / 第 250 条 / 第 480 条：目标索引必须稳定落在 [start, end) 内
  for (const targetIdx of [0, 12, 250, 480, 499]) {
    const winJump = fw.computeFeedWindow({
      keys,
      heights,
      scrollTop: totalH - 900,
      viewportHeight: 900,
      desktop: true,
      followBottom: false,
      anchorIndex: targetIdx,
    });
    assert.ok(
      targetIdx >= winJump.start && targetIdx < winJump.end,
      `JumpRail 目标 idx=${targetIdx} 必须落在滑窗 [${winJump.start}, ${winJump.end}) 内`,
    );
    assert.ok(winJump.end - winJump.start <= 50, '跳转后仍维持有界滑窗');
  }

  // 2) UP-13 展开态跨滑窗保活：展开消息 #10，滚到底部 [470, 500) 后仍保留其挂载索引且记录不丢
  const expStore = fw.createExpandedReplyStore();
  assert.equal(expStore.isExpanded('topic-1', 'turn-10'), false);
  expStore.setExpanded('topic-1', 'turn-10', true);
  assert.equal(expStore.isExpanded('topic-1', 'turn-10'), true);
  const mounted = fw.computeMountedIndices(winBottom.start, winBottom.end, [10]);
  assert.ok(mounted.includes(10), '已展开 UP-13 项滚出滑窗后应在保活集合中');
  assert.ok(mounted.length <= (winBottom.end - winBottom.start) + 1);
  // 滚回顶部附近后仍处于展开态
  assert.equal(expStore.isExpanded('topic-1', 'turn-10'), true);
  expStore.setExpanded('topic-1', 'turn-10', false);
  assert.equal(expStore.isExpanded('topic-1', 'turn-10'), false);

  // 3) 共享 ResizeObserver：50 个元素共用 1 个 ResizeObserver，退订完毕后自动 disconnect 归零
  const prevRo = globalThis.ResizeObserver;
  const prevRaf = globalThis.requestAnimationFrame;
  const prevCaf = globalThis.cancelAnimationFrame;
  let roCreated = 0;
  let roDisconnected = 0;
  let lastCb = null;
  const rafQueue = [];
  globalThis.ResizeObserver = class FakeRO {
    constructor(cb) {
      roCreated += 1;
      lastCb = cb;
      this.targets = new Set();
    }
    observe(el) { this.targets.add(el); }
    unobserve(el) { this.targets.delete(el); }
    disconnect() {
      roDisconnected += 1;
      this.targets.clear();
    }
  };
  globalThis.requestAnimationFrame = (fn) => {
    rafQueue.push(fn);
    return rafQueue.length;
  };
  globalThis.cancelAnimationFrame = () => {};
  try {
    const els = Array.from({ length: 50 }, (_, i) => ({ id: i }));
    const hits = new Map();
    const offs = els.map((el) => fw.observeResize(el, () => hits.set(el.id, (hits.get(el.id) ?? 0) + 1)));
    assert.equal(roCreated, 1, '50 个目标必须共享唯一 ResizeObserver 实例');
    assert.equal(fw.sharedResizeObserverCount(), 1);
    // 同一帧内重复触发 3 次，rAF 合并只执行 1 次回调
    lastCb([{ target: els[3] }, { target: els[3] }, { target: els[7] }]);
    assert.equal(hits.size, 0, '应延迟到 rAF 合并批处理');
    while (rafQueue.length) rafQueue.shift()();
    assert.equal(hits.get(3), 1);
    assert.equal(hits.get(7), 1);
    offs.forEach((off) => off());
    assert.equal(fw.sharedResizeObserverCount(), 0);
    assert.equal(roDisconnected, 1);
  } finally {
    if (prevRo === undefined) delete globalThis.ResizeObserver; else globalThis.ResizeObserver = prevRo;
    if (prevRaf === undefined) delete globalThis.requestAnimationFrame; else globalThis.requestAnimationFrame = prevRaf;
    if (prevCaf === undefined) delete globalThis.cancelAnimationFrame; else globalThis.cancelAnimationFrame = prevCaf;
  }

  // 4) Conversation.tsx 接线：使用 feedWindow、严禁 content-visibility:auto、刷新 JumpRail marks、保留 UP-13 展开态监听
  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /from '\.\/feedWindow'/u);
  assert.doesNotMatch(convSrc, /content-visibility\s*:\s*auto/u, '禁止在对话区使用 content-visibility: auto');
  assert.match(convSrc, /mobile-reply-fold-toggle/u, 'Conversation 须监听并跨滑窗保活 UP-13 展开态');
  assert.match(convSrc, /syncTopicStatusIndex/u, 'Conversation 须同步 AnswerFoot 轻量话题状态索引');
});

test('UI-B5 #6 200ms 延迟静态骨架屏：妙搭 index.html + selfhost/index.html 双入口均含 6 主题底色与 index.tsx 收口', () => {
  for (const rel of ['index.html', 'selfhost/index.html']) {
    const html = readClient(rel);
    assert.match(html, /id="boot-ph"/u, `${rel} 缺少 #boot-ph 骨架屏`);
    assert.match(html, /data-boot-skeleton="1"/u, `${rel} 缺少 data-boot-skeleton="1"`);
    assert.match(html, /boot-ph-in\s+0s\s+linear\s+(?:200ms|\.2s|0\.2s)\s+forwards/u, `${rel} 骨架屏须为 200ms 纯 CSS 延迟显影`);
    assert.match(html, /--cv-root-bg/u, `${rel} 骨架屏须复用 --cv-root-bg 根底色变量`);
    assert.match(html, /--cv-skel-fg/u, `${rel} 骨架屏须按深浅主题设置 --cv-skel-fg`);
    for (const [pal, bg] of [
      ['mist', '#f6f8fb'],
      ['paper', '#faf8f3'],
      ['sage', '#f4f8f5'],
      ['rose', '#faf6f8'],
      ['obsidian', '#0c0e13'],
      ['nord', '#101620'],
    ]) {
      assert.match(html, new RegExp(`${pal}\\s*:\\s*['"]${bg}['"]`, 'i'), `${rel} 缺少 ${pal} 主题底色 ${bg}`);
    }
    assert.doesNotMatch(html, /shimmer|skeleton-pulse|infinite/iu, `${rel} 静态骨架屏禁止无限闪烁动画`);
  }

  const idxSrc = readClient('src/index.tsx');
  assert.match(idxSrc, /boot-ph|bootReady/u, 'index.tsx 须衔接静态骨架屏卸载/就绪标记');
  assert.match(idxSrc, /installCoveyBrandHeadGuard/u, 'index.tsx 须保留品牌头守卫');
});

test('UI-B5 #7 syncMeta.ts 拆元信息与 pollPlan.ts / use-workbench.ts 自适应退避轮询（带上限 + 交互秒回最快档）', async () => {
  const sm = transpileExports('lib/syncMeta.ts');
  assert.equal(typeof sm.reconcileSnapshotWithSyncMeta, 'function');
  assert.equal(typeof sm.getSyncedAt, 'function');
  assert.equal(typeof sm.setSyncedAt, 'function');
  assert.equal(typeof sm.resetSyncMeta, 'function');

  sm.resetSyncMeta();
  const s1 = sm.reconcileSnapshotWithSyncMeta(undefined, {
    synced_at: '2026-12-14T01:00:00Z',
    local_synced_at: '2026-12-14T01:00:00Z',
    topics: [{ key: 't1', title: '话题一', state: '做完', updated_at: 100 }],
    projects: [],
    questions: [],
    butler_key: 'b1',
  });
  assert.equal(sm.getSyncedAt(), '2026-12-14T01:00:00Z');
  assert.equal(s1.synced_at, '2026-12-14T01:00:00Z');

  // 仅 synced_at 变化、正文数据完全一致：返回同一个对象引用（零全站重绘），且读取 s1.synced_at 自动拿到最新值
  const s2 = sm.reconcileSnapshotWithSyncMeta(s1, {
    synced_at: '2026-12-14T01:00:05Z',
    local_synced_at: '2026-12-14T01:00:05Z',
    topics: [{ key: 't1', title: '话题一', state: '做完', updated_at: 100 }],
    projects: [],
    questions: [],
    butler_key: 'b1',
  });
  assert.equal(s2, s1, '仅 synced_at 变化时必须返回旧快照引用避免全站重渲染');
  assert.equal(sm.getSyncedAt(), '2026-12-14T01:00:05Z');
  assert.equal(s2.synced_at, '2026-12-14T01:00:05Z', 'Shell/Board 直接读取 snap.synced_at 仍须实时拿到最新同步时间');

  // 内容真变化时返回新引用
  const s3 = sm.reconcileSnapshotWithSyncMeta(s2, {
    synced_at: '2026-12-14T01:00:08Z',
    local_synced_at: '2026-12-14T01:00:08Z',
    topics: [{ key: 't1', title: '话题一（已更新）', state: '做完', updated_at: 105 }],
    projects: [],
    questions: [],
    butler_key: 'b1',
  });
  assert.notEqual(s3, s2, '内容变化时须返回新快照引用');
  assert.equal(s3.topics[0].title, '话题一（已更新）');

  // 自适应退避轮询（pollPlan.ts）
  const pp = await import('../client/src/cv/pollPlan.ts');
  assert.equal(typeof pp.adaptivePollMs, 'function');
  assert.equal(typeof pp.createPollBackoffController, 'function');
  assert.ok(pp.POLL_IDLE_MAX_MS >= 10000 && pp.POLL_IDLE_MAX_MS <= 30000);
  assert.equal(pp.POLL_ERROR_MAX_MS, 30000);

  // 1) 后台隐藏停轮询
  assert.equal(pp.adaptivePollMs({ active: true, fastMs: 1000, hidden: true }), false);
  // 2) 运行中走最快档
  assert.equal(pp.adaptivePollMs({ active: true, fastMs: 600, idleMs: 300_000 }), 600);
  // 3) 空闲逐步退避且有上限
  const p0 = pp.adaptivePollMs({ active: false, fastMs: 1000, baseMs: 2500, idleMs: 0 });
  const p20 = pp.adaptivePollMs({ active: false, fastMs: 1000, baseMs: 2500, idleMs: 20_000 });
  const p60 = pp.adaptivePollMs({ active: false, fastMs: 1000, baseMs: 2500, idleMs: 60_000 });
  const p120 = pp.adaptivePollMs({ active: false, fastMs: 1000, baseMs: 2500, idleMs: 120_000 });
  const p600 = pp.adaptivePollMs({ active: false, fastMs: 1000, baseMs: 2500, idleMs: 600_000 });
  assert.equal(p0, 1000, '用户刚交互（idleMs=0）应立即处于最快档');
  assert.ok(p20 >= 2500 && p60 > p20 && p120 >= p60 && p600 === pp.POLL_IDLE_MAX_MS, '空闲退避应递增且封顶于 POLL_IDLE_MAX_MS');

  // 4) 连续报错指数退避且封顶 30s
  const e1 = pp.adaptivePollMs({ active: false, fastMs: 1000, consecutiveFails: 1 });
  const e2 = pp.adaptivePollMs({ active: false, fastMs: 1000, consecutiveFails: 2 });
  const e3 = pp.adaptivePollMs({ active: false, fastMs: 1000, consecutiveFails: 3 });
  const e10 = pp.adaptivePollMs({ active: false, fastMs: 1000, consecutiveFails: 10 });
  assert.ok(e1 < e2 && e2 < e3 && e10 === pp.POLL_ERROR_MAX_MS);

  // 5) 交互控制器：退避状态下用户一交互立刻回到最快档并触发唤醒补拉
  let fakeNow = 100_000;
  const ctrl = pp.createPollBackoffController(() => fakeNow);
  ctrl.recordFetchAt(fakeNow);
  fakeNow += 200_000; // 空闲 200s -> 处于最大退避档
  assert.equal(ctrl.interval({ active: false, fastMs: 1000, baseMs: 2500 }), pp.POLL_IDLE_MAX_MS);
  const woke = ctrl.noteInteraction(1000);
  assert.equal(woke, true, '退避态用户交互应触发立即唤醒补拉');
  assert.equal(ctrl.interval({ active: false, fastMs: 1000, baseMs: 2500 }), 1000, '用户一有交互立刻回到最快档');

  // 6) use-workbench.ts 接线与 T188 护栏
  const wbSrc = readClient('src/hooks/use-workbench.ts');
  assert.match(wbSrc, /reconcileSnapshotWithSyncMeta/u);
  assert.match(wbSrc, /adaptivePollMs/u);
  assert.match(wbSrc, /pointerdown/u);
  assert.match(wbSrc, /visibilitychange/u);

  const syncSvc = readFileSync(join(ROOT, 'server/modules/workbench/workbench.sync.service.ts'), 'utf8');
  assert.match(syncSvc, /INBOX_LOOKBACK_SEQ\s*=\s*512\b/u, 'T188 INBOX_LOOKBACK_SEQ=512 必须完好');
});

/* ================= 最终合流冒烟（T334）5 项回归修复：旧红（7e71f43f）新绿 ================= */

test('UI-B5 #8 回归修复（阻断 #1）：JumpRail 跳转后拖原生滚动条释放锚点不白屏、清锚同步 feedScrollTop、?seq=/后退关闭 followBottom', async () => {
  const fw = await import('../client/src/cv/feedWindow.ts');
  assert.equal(typeof fw.isScrollbarPointerDown, 'function', 'feedWindow 须导出 isScrollbarPointerDown 识别原生滚动条拖拽');
  assert.equal(typeof fw.shouldReleaseAnchorOnScroll, 'function', 'feedWindow 须导出 shouldReleaseAnchorOnScroll 在滚离锚点时释放滑窗');

  // 1) 经典滚动条（offsetWidth > clientWidth）与 macOS 覆盖式滚动条识别
  assert.equal(
    fw.isScrollbarPointerDown({
      targetIsContainer: true,
      clientX: 1008,
      rectLeft: 0,
      rectRight: 1015,
      clientWidth: 1000,
      offsetWidth: 1015,
      scrollHeight: 15000,
      clientHeight: 800,
    }),
    true,
    '点击经典右侧原生滚动条须判定为滚动条拖拽',
  );
  assert.equal(
    fw.isScrollbarPointerDown({
      targetIsContainer: false,
      clientX: 480,
      rectLeft: 0,
      rectRight: 1015,
      clientWidth: 1000,
      offsetWidth: 1015,
      scrollHeight: 15000,
      clientHeight: 800,
    }),
    false,
    '点击内容区不得误判为滚动条拖拽',
  );
  assert.equal(
    fw.isScrollbarPointerDown({
      targetIsContainer: true,
      clientX: 992,
      rectLeft: 0,
      rectRight: 1000,
      clientWidth: 1000,
      offsetWidth: 1000,
      scrollHeight: 15000,
      clientHeight: 800,
    }),
    true,
    '点击 macOS 覆盖式滚动条右缘须判定为滚动条拖拽',
  );

  // 2) 模拟 300 条（150 轮）话题点 JumpRail #4 落位后，拖原生滚动条到 50% 必须释放锚点并切到中段滑窗
  const keys = Array.from({ length: 150 }, (_, i) => `g-${i}`);
  const heights = new Map(keys.map((k) => [k, 180]));
  const totalH = 150 * 180;
  const winAfterJump = fw.computeFeedWindow({
    keys,
    heights,
    scrollTop: 720,
    viewportHeight: 800,
    desktop: true,
    followBottom: false,
    anchorIndex: 4,
  });
  assert.equal(winAfterJump.start, 0);
  const midScrollTop = Math.round(totalH * 0.5);
  const candidateMid = fw.computeFeedWindow({
    keys,
    heights,
    scrollTop: midScrollTop,
    viewportHeight: 800,
    desktop: true,
    followBottom: false,
    anchorIndex: null,
  });
  assert.equal(
    fw.shouldReleaseAnchorOnScroll({
      anchorIndex: 4,
      anchorLanded: true,
      candidateStart: candidateMid.start,
      candidateEnd: candidateMid.end,
      scrollTop: midScrollTop,
      anchorScrollTop: 720,
      scrollbarDragging: false,
    }),
    true,
    '滚离 JumpRail 锚点到中段时必须释放 anchorIndex，禁止锁死旧区段白屏',
  );
  assert.ok(candidateMid.start > 34 && candidateMid.end > candidateMid.start, '释放后滑窗须覆盖 50% 视口区间');

  // 3) Conversation.tsx 接线：滚动条拖拽、滚离锚点自动释放、clearJumpAnchor 同步 feedScrollTop、revealSeq 关 followBottom
  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /isScrollbarPointerDown\(/u, 'Conversation 须在 pointerdown 上识别原生滚动条拖拽并清锚');
  assert.match(convSrc, /shouldReleaseAnchorOnScroll\(/u, 'Conversation 须在 syncWindowFromScroll 中滚离锚点时释放 anchorIndex');
  assert.match(convSrc, /const clearJumpAnchor = useCallback\([\s\S]*?setFeedScrollTop\(/u, 'clearJumpAnchor 必须同步当前 box.current.scrollTop');
  assert.match(convSrc, /useEffect\(\(\) => \{[\s\S]*?effectiveAnchor === null[\s\S]*?setFollowBottom\(false\)/u, 'URL ?seq= / 浏览器后退 / JumpRail 定位生效时须关闭 followBottom');
});

test('UI-B5 #9 回归修复（高危 #2）：selfhost/main.tsx 与 index.tsx 一致调用 dismissBootSkeleton()', () => {
  const selfhostMain = readClient('src/selfhost/main.tsx');
  assert.match(selfhostMain, /function dismissBootSkeleton\(/u, 'selfhost/main.tsx 必须定义或接入 dismissBootSkeleton()');
  assert.match(selfhostMain, /dataset\.bootReady\s*=\s*'1'/u, 'selfhost/main.tsx 必须标记 document.documentElement.dataset.bootReady = "1"');
  assert.match(selfhostMain, /dismissBootSkeleton\(\);\s*[\r\n]+\s*createRoot\(/u, 'selfhost/main.tsx 必须在 createRoot 渲染前调用 dismissBootSkeleton()');

  // 实际执行 selfhost/main.tsx 导出的 dismissBootSkeleton，验证 DOM 行为与 index.tsx 一致
  const removed = [];
  const fakePh = { parentNode: { removeChild: (n) => removed.push(n) } };
  const fakeDoc = {
    documentElement: { dataset: {} },
    getElementById: (id) => (id === 'boot-ph' ? fakePh : { id }),
  };
  const prevDoc = globalThis.document;
  globalThis.document = fakeDoc;
  try {
    const mod = transpileExports('selfhost/main.tsx', {
      'react-dom/client': { createRoot: () => ({ render: () => {} }) },
      'react-dom': { createPortal: () => null },
      'react-router-dom': { BrowserRouter: () => null },
      'react-error-boundary': { ErrorBoundary: () => null },
      './AppContainer': { AppContainer: () => null },
      './ErrorRender': { ErrorRender: () => null },
      '../app.tsx': { default: () => null },
      '@client/src/components/ui/sonner': { Toaster: () => null },
      '@client/src/cv/ThemeLayer': { ThemeLayer: () => null },
    });
    assert.equal(typeof mod.dismissBootSkeleton, 'function');
    assert.equal(fakeDoc.documentElement.dataset.bootReady, '1', 'selfhost 启动后须写入 dataset.bootReady = "1"');
    assert.equal(removed.length, 1, 'selfhost 启动后须主动摘除 #boot-ph');
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
  }
});

test('UI-B5 #10 回归修复（中危 #3）：chatTurn 传 turnStatus、processFold 识别 done 完成态、ProcessTimeline 计时器不被轮询换 steps 引用清掉', async () => {
  const pf = await import('../client/src/cv/processFold.ts');
  // 真实 Covey 后端完成轮 status 为 'done'（兼容 'completed'），必须可触发 2.6s 自动折叠；停/报错仍严禁折叠
  assert.equal(pf.isAutoFoldEligibleStatus('done'), true, '真实后端完成轮 status="done" 必须允许 2.6s 自动折叠');
  assert.equal(pf.isAutoFoldEligibleStatus('completed'), true);
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'done', hasOpenContent: true }),
    true,
    'live true->false 且 status="done" 有展开内容时须安排 2.6s 自动折叠',
  );
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'stopped', hasOpenContent: true }),
    false,
    '手动停止轮绝不自动折叠',
  );
  assert.equal(
    pf.shouldScheduleAutoFold({ prevLive: true, live: false, status: 'failed', hasOpenContent: true }),
    false,
    '报错轮绝不自动折叠',
  );

  // chatTurn.tsx 必须把 turnStatus={turn.status} 和 onAutoFold 传给 ProcessTimeline
  const chatTurnSrc = readCv('chatTurn.tsx');
  assert.match(chatTurnSrc, /<ProcessTimeline[\s\S]*?turnStatus=\{turn\.status\}/u, 'chatTurn.tsx 调用 ProcessTimeline 必须传 turnStatus={turn.status}');
  assert.match(chatTurnSrc, /<ProcessTimeline[\s\S]*?onAutoFold=/u, 'chatTurn.tsx 须接 onAutoFold 收起已完成的过程面板');

  // ProcessTimeline.tsx 的自动折叠 effect 依赖不得包含 steps 或 onAutoFold（防轮询换引用清掉 2.6s 计时器）
  const ptSrc = readCv('ProcessTimeline.tsx');
  const autoFoldBlock = ptSrc.slice(ptSrc.indexOf('shouldScheduleAutoFold'));
  const depsMatch = autoFoldBlock.match(/\}\s*,\s*\[([^\]]*)\]\s*\)/u);
  assert.ok(depsMatch, 'ProcessTimeline.tsx 须保留自动折叠 useEffect 依赖数组');
  assert.doesNotMatch(depsMatch[1], /\bsteps\b/u, '自动折叠 useEffect 依赖不得含 steps，防止轮询换新数组引用清掉 2.6s 计时器');
  assert.doesNotMatch(depsMatch[1], /\bonAutoFold\b/u, '自动折叠 useEffect 依赖不得含 onAutoFold，防止父组件重渲染清掉 2.6s 计时器');
});

test('UI-B5 #11 回归修复（中危 #4）：UP-13 展开态接入 chatTurn/expandedReplyStore 跨页返回保活且高亮轮 hl 不反转', async () => {
  const fw = await import('../client/src/cv/feedWindow.ts');
  assert.equal(typeof fw.replyExpandKey, 'function', 'feedWindow 须导出 replyExpandKey 对齐 chatTurn 与 Conversation 键名');
  assert.equal(typeof fw.resolveReplyToggle, 'function', 'feedWindow 须导出 resolveReplyToggle 保证 hl=true 时点击不反转状态');

  // 1) 订阅通知 + 跨页（重新读取同 store）保活
  const store = fw.createExpandedReplyStore();
  assert.equal(typeof store.subscribe, 'function', 'ExpandedReplyStore 须支持 subscribe 通知 Conversation 更新保活索引');
  let notifies = 0;
  const off = store.subscribe(() => { notifies += 1; });
  const key = fw.replyExpandKey({ key: 'agent-57', seq: 114 });
  assert.equal(key, 'agent-57');
  store.setExpanded('t-up13-win', key, true);
  assert.equal(notifies, 1);
  // 模拟切去 /board 再返回重新挂载读取
  assert.equal(store.isExpanded('t-up13-win', key), true, '切页返回重新挂载须从 store 读回已展开态');
  off();

  // 2) hl=true 高亮轮状态一致性核对（绝不反转）
  // 场景：hl=true 且 bodyExpanded=false -> 当前页面展示为展开（foldedBody=false），点击“收起”须得到 nextExpanded=false
  assert.equal(fw.resolveReplyToggle({ foldedBody: true }), true, '当前折叠点击应变为展开');
  assert.equal(fw.resolveReplyToggle({ foldedBody: false }), false, '当前展开（含 hl=true 临时展开）点击应变为收起，不得反转成 expanded=true');

  // 3) chatTurn.tsx 与 Conversation.tsx 接线核查（同时守住 UP-13 原有 foldedBody 行）
  const chatTurnSrc = readCv('chatTurn.tsx');
  assert.match(chatTurnSrc, /expandedReplyStore\.isExpanded\(/u, 'chatTurn.tsx 须从 expandedReplyStore 初始化/同步展开态以支持跨页返回保活');
  assert.match(chatTurnSrc, /expandedReplyStore\.setExpanded\(/u, 'chatTurn.tsx 点击切换时须直接写入 expandedReplyStore 保持单一真源');
  assert.match(chatTurnSrc, /resolveReplyToggle\(/u, 'chatTurn.tsx 须使用 resolveReplyToggle 避免 hl=true 状态反转');
  assert.match(chatTurnSrc, /const foldedBody: boolean = foldableBody && !bodyExpanded && !hl;/u, '须保留 UP-13 原有 foldedBody 契约');

  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /expandedReplyStore\.subscribe\(/u, 'Conversation.tsx 须订阅 expandedReplyStore 而非靠 DOM 猜测反转写入');
  assert.match(convSrc, /replyExpandKey\(/u, 'Conversation.tsx 保活索引须按 replyExpandKey 匹配 agent turn');
});

test('UI-B5 #12 回归修复（中危 #5）：15s 退避态在距上次拉取 <1s 内交互须按余量提前唤醒，且后续点击仍可唤醒（不加 window.focus）', async () => {
  const pp = await import('../client/src/cv/pollPlan.ts');
  let fakeNow = 100_000;
  const ctrl = pp.createPollBackoffController(() => fakeNow);
  assert.equal(typeof ctrl.planInteractionWake, 'function', 'PollBackoffController 须导出 planInteractionWake 返回延迟唤醒毫秒数');

  // 1) 静置进入 15s 最大退避档，且刚刚在 t=300_000 完成一次 15s 轮询
  ctrl.recordFetchAt(fakeNow);
  fakeNow += 200_000;
  assert.equal(ctrl.interval({ active: false, fastMs: 1000, baseMs: 2500 }), pp.POLL_IDLE_MAX_MS);
  ctrl.recordFetchAt(fakeNow); // t=300_000 刚拉完，TanStack Query 已排期 15s 后

  // 2) 400ms 后（< 1s）发生首次用户交互：必须返回剩余等待 600ms（而非放弃唤醒硬等 15s）
  fakeNow += 400; // t=300_400
  const wakeDelay = ctrl.planInteractionWake(1000);
  assert.equal(wakeDelay, 600, '退避态在距上次拉取 400ms 时交互，须排期 600ms 后提前拉取（不能硬等 15s）');
  assert.equal(ctrl.interval({ active: false, fastMs: 1000, baseMs: 2500 }), 1000, '交互后轮询间隔立即回到最快档');

  // 3) 若定时器尚未拉取，1.1s 后（t=301_500）再次点击：不得被吞掉，必须立即唤醒（返回 0 / noteInteraction=true）
  fakeNow += 1100; // t=301_500，距上次拉取已 1500ms >= 1000ms
  assert.equal(ctrl.noteInteraction(1000), true, '上次 <1s 交互被延后后，1s 后的再次点击仍须能立即唤醒');

  // 4) 拉取完成后处于正常最快档，再次点击不再重复触发冗余补拉
  ctrl.recordFetchAt(fakeNow);
  fakeNow += 300;
  assert.equal(ctrl.planInteractionWake(1000), null, '已在最快档且无待唤醒时点击不应触发冗余补拉');

  // 5) use-workbench.ts 接线核查：用 planInteractionWake 排期延迟唤醒，且按范围约定不加 window.focus
  const wbSrc = readClient('src/hooks/use-workbench.ts');
  assert.match(wbSrc, /planInteractionWake\(/u, 'use-workbench.ts 须使用 planInteractionWake 支持 <1s 交互延迟唤醒');
  assert.match(wbSrc, /setTimeout\(/u, 'use-workbench.ts 须在 delay > 0 时排期提前唤醒，缩短已排期的 15s 定时器');
  assert.doesNotMatch(wbSrc, /addEventListener\(['"]focus['"]/u, '按本轮范围约定，不加 window.focus 监听');
});
