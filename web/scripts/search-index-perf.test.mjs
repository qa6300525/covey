// ⌘K 预建小写搜索索引性能基准（1,200 话题规模）：对比改造前无索引基线与改造后索引方案的打开、键入与增量更新耗时
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { getSearchIndex, searchMemoryIndexed } from '../client/src/cv/searchIndex.ts';
import { quickSections } from '../client/src/cv/quickSwitch.ts';
import { searchTerms } from '../shared/search.ts';

const NOW = 1_800_000_000;
const TOPIC_COUNT = 1200;
const PROJECT_COUNT = 30;
const MEMORY_COUNT = 300;

function makeBenchmarkData() {
  const words = ['看板', '侧栏', '搜索索引', '弹窗', '发布', '回滚', '飞书卡片', '额度校准', '专项汇总', '自动上线', '冷启缓存', '排队编辑'];
  const projects = Array.from({ length: PROJECT_COUNT }, (_, i) => ({
    key: `proj_${i + 1}`,
    title: `专项 ${i + 1} · ${words[i % words.length]}优化`,
    goal: `完成 ${words[(i + 3) % words.length]} 的稳定性治理与压测`,
    status: i < 24 ? '在做' : '做完',
    status_reason: '',
    updated_at: NOW - i * 3600,
    counts: { topics: 40, waiting: i < 3 ? 1 : 0, running: i < 5 ? 2 : 0 },
  }));

  const tones = ['done', 'done', 'done', 'done', 'done', 'done', 'cancelled', 'idle', 'running', 'queued', 'waiting', 'result'];
  const stateOf = {
    done: '做完',
    cancelled: '已停止',
    idle: '空闲',
    running: '在做',
    queued: '在做',
    waiting: '等你',
    result: '做完',
  };

  const topics = Array.from({ length: TOPIC_COUNT }, (_, i) => {
    const n = i + 1;
    const tone = i < 18 ? tones[8 + (i % 4)] : tones[i % 8];
    const p = i % 5 === 0 ? null : projects[i % PROJECT_COUNT];
    return {
      key: `topic_${n}`,
      kind: 'topic',
      number: n,
      title: `Covey ${words[i % words.length]} 排查与${words[(i + 5) % words.length]}修复 #${n}`,
      project_key: p ? p.key : null,
      harness: i % 2 === 0 ? 'claude' : 'codex',
      model: 'opus',
      workspace: 'covey',
      state: stateOf[tone],
      tone,
      round: (i % 6) + 1,
      updated_at: NOW - (TOPIC_COUNT - i) * 120,
      unseen: tone === 'result',
      board: '',
      ...(i < 4 ? { pinned_at: NOW - i * 60 } : {}),
      ...(i % 17 === 0 ? { chat: { id: `oc_${i % 4}`, name: `协作群${i % 4}`, left: false } } : {}),
      gist: {
        essence: `针对 ${words[(i + 2) % words.length]} 场景补齐自动化校验与监控告警`,
        goal: `压低延迟并消除回归风险 ${n}`,
        involves: 'covey',
      },
      view: {
        tone,
        group: tone === 'waiting' ? 'act' : (tone === 'running' || tone === 'queued') ? 'running' : tone === 'result' ? 'result' : 'calm',
        pressing: tone === 'waiting',
        live: tone === 'waiting' || tone === 'running' || tone === 'queued' || tone === 'result',
        unread_result: tone === 'result',
        sort_key: tone === 'waiting' ? 0 : tone === 'running' ? 3 : tone === 'queued' ? 4 : tone === 'result' ? 5 : 6,
      },
    };
  });

  const memories = Array.from({ length: MEMORY_COUNT }, (_, i) => [
    `M${String(i + 1).padStart(4, '0')}`,
    `记忆条目 ${i + 1}：关于 ${words[i % words.length]} 与 Covey 弹窗交互规范`,
    `global:m_${i + 1}`,
    i % 3 === 0 ? 'rule' : 'note',
    'global',
  ]);

  return {
    snap: {
      topics,
      projects,
      questions: [],
      asks: [],
      butler_key: null,
      synced_at: new Date(NOW * 1000).toISOString(),
    },
    memories,
  };
}

// 复现改造前无索引的朴素扫描实现（每轮重拼字符串 + toLowerCase + 全量 sort）用于严格前后耗时对比
function naiveQuickOpen(snap) {
  const topics = snap.topics.filter((t) => t.kind === 'topic');
  const pinned = topics.filter((t) => typeof t.pinned_at === 'number').sort((a, b) => (a.pinned_at ?? 0) - (b.pinned_at ?? 0));
  const pinKeys = new Set(pinned.map((t) => t.key));
  const live = topics
    .filter((t) => !pinKeys.has(t.key) && ['waiting', 'stopped', 'stuck', 'running', 'queued', 'result'].includes(t.tone))
    .sort((a, b) => b.updated_at - a.updated_at);
  const liveKeys = new Set(live.map((t) => t.key));
  const recent = [...topics]
    .filter((t) => !pinKeys.has(t.key) && !liveKeys.has(t.key))
    .sort((a, b) => b.updated_at - a.updated_at)
    .slice(0, 6);
  return { pinned: pinned.slice(0, 8), live: live.slice(0, 8), recent };
}

function naiveQuickType(snap, query) {
  const terms = searchTerms(query);
  const byProj = new Map(snap.projects.map((p) => [p.key, p.title]));
  const hits = [];
  for (const t of snap.topics) {
    if (t.kind !== 'topic') continue;
    const proj = t.project_key ? (byProj.get(t.project_key) ?? '') : '';
    const hay = `${t.title} ${t.gist?.essence ?? ''} ${t.gist?.goal ?? ''} ${t.chat?.name ?? ''} ${proj}`.toLowerCase();
    const ok = terms.every((term) => (term.num !== null ? t.number === term.num : hay.includes(term.low)));
    if (ok) hits.push(t);
  }
  hits.sort((a, b) => b.updated_at - a.updated_at);
  return hits.slice(0, 12);
}

function measureMs(fn, runs = 40) {
  for (let i = 0; i < 5; i += 1) fn();
  const samples = [];
  for (let i = 0; i < runs; i += 1) {
    const t0 = performance.now();
    fn();
    samples.push(performance.now() - t0);
  }
  samples.sort((a, b) => a - b);
  const avg = samples.reduce((s, x) => s + x, 0) / samples.length;
  const p95 = samples[Math.min(samples.length - 1, Math.floor(samples.length * 0.95))];
  return { avg, p95 };
}

function runQuick(snap, q, now = NOW) {
  return quickSections({
    q,
    topics: snap.topics,
    projects: snap.projects,
    hasButler: false,
    memory: [],
    server: null,
    now,
  });
}

test('1,200 话题规模下预建索引显著压低 ⌘K 打开、键入与增量更新耗时（远低于 30 ms 目标）', () => {
  const { snap, memories } = makeBenchmarkData();

  // 预热一次索引（模拟快照到达后已随快照建好）
  const idx = getSearchIndex(snap.topics, snap.projects);
  assert.equal(idx.topics.length, TOPIC_COUNT);
  assert.equal(idx.byNumber.get(514)?.topic.number, 514);

  // 1. ⌘K 打开（空查询）
  const openBefore = measureMs(() => naiveQuickOpen(snap));
  const openAfter = measureMs(() => runQuick(snap, ''));

  // 2. ⌘K 连续键入多类查询
  const queries = ['发布', 'covey 弹窗', 'T514', '看板 修复'];
  const typeBefore = measureMs(() => {
    for (const q of queries) naiveQuickType(snap, q);
  });
  const typeAfter = measureMs(() => {
    for (const q of queries) runQuick(snap, q);
  });

  // 3. 增量快照变更（仅 1 条话题换新对象，其余 1,199 条复用 WeakMap 缓存）
  const incrAfter = measureMs(() => {
    const nextTopics = snap.topics.slice();
    nextTopics[0] = { ...nextTopics[0], updated_at: NOW + 1, title: `${nextTopics[0].title} 更新` };
    const nextSnap = { ...snap, topics: nextTopics };
    runQuick(nextSnap, '', NOW + 1);
    runQuick(nextSnap, 'covey 弹窗', NOW + 1);
  });

  // 4. 记忆标题预建索引检索
  const memHits = searchMemoryIndexed(memories, 'covey 弹窗', 20);
  assert.ok(memHits.length > 0);
  assert.equal(memHits[0].scope, 'global');

  // 输出可核验的实测前后耗时
  console.log(
    `[search-index-perf N=${TOPIC_COUNT}] `
    + `open: baseline avg=${openBefore.avg.toFixed(3)}ms p95=${openBefore.p95.toFixed(3)}ms -> indexed avg=${openAfter.avg.toFixed(3)}ms p95=${openAfter.p95.toFixed(3)}ms | `
    + `type(4q): baseline avg=${typeBefore.avg.toFixed(3)}ms p95=${typeBefore.p95.toFixed(3)}ms -> indexed avg=${typeAfter.avg.toFixed(3)}ms p95=${typeAfter.p95.toFixed(3)}ms | `
    + `incremental(1/1200)+open+type: avg=${incrAfter.avg.toFixed(3)}ms p95=${incrAfter.p95.toFixed(3)}ms`,
  );

  // 功能等价核对：T514 精确命中
  const t514 = runQuick(snap, 'T514').flatMap((s) => s.items);
  assert.ok(t514.some((it) => it.id === 't:topic_514'));
  const kwHits = runQuick(snap, 'covey 弹窗').flatMap((s) => s.items);
  assert.ok(kwHits.length > 0);

  // 性能门槛断言（远低于 30 ms 目标且显著优于无索引基线）
  assert.ok(openAfter.p95 < 5, `⌘K 空态打开 p95=${openAfter.p95.toFixed(3)}ms 应低于 5 ms`);
  assert.ok(typeAfter.p95 < 15, `⌘K 4 次键入累计 p95=${typeAfter.p95.toFixed(3)}ms 应低于 15 ms`);
  assert.ok(incrAfter.p95 < 30, `增量更新后打开+键入 p95=${incrAfter.p95.toFixed(3)}ms 应低于 30 ms`);
  assert.ok(openAfter.avg < openBefore.avg, '索引空态打开应快于无索引基线');
  assert.ok(typeAfter.avg < typeBefore.avg, '索引键入检索应快于无索引基线');
});
