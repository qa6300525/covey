// 用量页和看板「本周用量」的数（client/src/cv/usageData.ts）：node --test scripts/usage.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { axisText, cachePct, dayWords, niceTicks, shownDays, spanOf, sumDays, tokText, weekWord, xTicks } from '../client/src/cv/usageData.ts';
import { usageFromSnapshot } from '../shared/usage.ts';

const day = (date, f = {}) => ({ date, tasks: 0, topics: 0, tokens: 0, input: 0, cache: 0, output: 0, untracked: 0, ...f });
const dates = (from, n) => Array.from({ length: n }, (_, i) => new Date(Date.parse(`${from}T00:00:00Z`) + i * 86400000).toISOString().slice(0, 10));

test('星期按日期本身算，和浏览器时区无关', () => {
  assert.equal(weekWord('2026-11-21'), '周六');
  assert.equal(weekWord('2026-11-16'), '周一');
  assert.equal(dayWords('2026-11-20'), '11-20 周五');
});

test('记录开始之前的天不画（不是 0）；之后没任务的天照样在', () => {
  const u = { at: 0, first: '2026-11-17', spans: [], days: dates('2026-11-12', 10).map((d) => day(d, { tokens: d >= '2026-11-17' ? 5 : 0 })) };
  assert.deepEqual(shownDays(u, 7).map((d) => d.date), ['2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20', '2026-11-21']);
  assert.equal(shownDays({ ...u, first: null }, 7).length, 7);
  assert.equal(shownDays(u, 3).length, 3);
});

test('一段的合计用 Covey 算的（话题去重）；没有才把每天加起来', () => {
  const days = [day('2026-11-20', { tasks: 2, topics: 2, tokens: 10, input: 9, cache: 6 }), day('2026-11-21', { tasks: 1, topics: 1, tokens: 5, input: 4, cache: 4 })];
  const span = { days: 7, since: '2026-11-15', tasks: 3, topics: 2, tokens: 15, input: 13, cache: 10, output: 2, untracked: 0, harnesses: [{ title: 'Claude Code', tasks: 3, tokens: 15, input: 13, cache: 10, untracked: 0 }] };
  const u = { at: 0, first: null, days, spans: [span] };
  assert.equal(spanOf(u, 7).topics, 2);
  assert.equal(spanOf(u, 7).exact, true);
  const sum = spanOf(u, 30);
  assert.deepEqual([sum.tasks, sum.tokens, sum.exact, sum.harnesses.length], [3, 15, false, 0]);
  assert.deepEqual(sumDays(days), { tasks: 3, topics: 3, tokens: 15, input: 13, cache: 10, output: 0, untracked: 0 });
  assert.equal(cachePct(span), 77);
  assert.equal(cachePct({ input: 0, cache: 0 }), null);
});

test('token 的写法：浮窗和表格比大字多一位', () => {
  assert.deepEqual([0, 950, 8200, 51_000, 1_240_000, 12_400_000, 327_000_000, 2_634_207_066, 14_708_045_230].map(tokText),
    ['0', '950', '8.2K', '51K', '1.24M', '12.4M', '327M', '2.63B', '14.7B']);
});

test('纵轴刻度：步长 1、2、2.5、5 × 10 的幂，顶格不低于最大值', () => {
  assert.deepEqual(niceTicks(3_330_999_168), [0, 2e9, 4e9]);
  assert.deepEqual(niceTicks(2_851_540_307, 4), [0, 1e9, 2e9, 3e9]);
  assert.deepEqual(niceTicks(700, 3), [0, 250, 500, 750]);
  assert.deepEqual(niceTicks(0), [0]);
  assert.deepEqual([0, 5e8, 1e9, 2.5e9, 1.5e6, 2000].map(axisText), ['0', '500M', '1B', '2.5B', '1.5M', '2K']);
});

test('横轴：7 天每天都写；更长只写周一，排不下隔几个写', () => {
  const week = dates('2026-11-15', 7).map((d) => day(d));
  assert.deepEqual(xTicks(week, 3), [0, 1, 2, 3, 4, 5, 6]);
  const month = dates('2026-10-23', 30).map((d) => day(d));
  const mondays = xTicks(month, 10);
  assert.deepEqual(mondays.map((i) => month[i].date), ['2026-10-26', '2026-11-02', '2026-11-09', '2026-11-16']);
  assert.deepEqual(xTicks(month, 2).map((i) => month[i].date), ['2026-10-26', '2026-11-09']);
});

test('服务端读 Covey 的快照：没有 history（旧 Covey）是 null，认不得的字段当 0 或丢掉', () => {
  assert.equal(usageFromSnapshot(null), null);
  assert.equal(usageFromSnapshot({ days: 7, tasks: 3, daily: [] }), null);  // v15 的样子：只有卡片的数
  assert.equal(usageFromSnapshot({ history: { days: [], spans: [] } }), null);
  const u = usageFromSnapshot({
    at: 1795269492.5, days: 7, tasks: 1543,
    history: {
      days: [day('2026-11-20', { tasks: 3, tokens: 10 }), { date: '11-21', tasks: 1 }, { date: '2026-11-21', tasks: '2', tokens: -5, cache: 4 }],
      spans: [{ days: 7, since: '2026-11-15', tasks: 3, topics: 2, tokens: 10, harnesses: [{ title: 'Claude Code', tasks: 3, tokens: 10, output: 9 }] },
        { days: 0, tasks: 9 }, { days: 30, since: 'x' }],
      first: 'soon',
    },
  });
  assert.deepEqual(u.days.map((d) => [d.date, d.tasks, d.tokens, d.cache]), [['2026-11-20', 3, 10, 0], ['2026-11-21', 0, 0, 4]]);
  assert.deepEqual(u.spans.map((s) => [s.days, s.since, s.tasks]), [[7, '2026-11-15', 3], [30, '', 0]]);
  assert.deepEqual(u.spans[0].harnesses, [{ title: 'Claude Code', tasks: 3, tokens: 10, input: 0, cache: 0, untracked: 0 }]);
  assert.deepEqual([u.at, u.first], [1795269492.5, null]);
  assert.equal(usageFromSnapshot({ history: { days: [day('2026-11-21')], spans: [], first: '2026-10-17' } }).first, '2026-10-17');
});

// ---------- T1010：选哪几天、按话题 / 专项 / 模型 / Harness 拆开（client/src/cv/usageRange.ts、shared/usage.ts 的 usageDetailFromSnapshot） ----------
import {
  boundsOf, customRange, daysIn, monthGrid, paramsOf, presetRange, rangeOf, rankHarnesses, rankModels, rankProjects, rankTopics, shiftMonth,
  stepDay, topModel, topicLink, topicName, totalsOf, windowOf,
} from '../client/src/cv/usageRange.ts';
import { usageDetailFromSnapshot } from '../shared/usage.ts';

const detailOf = () => {
  const topics = [
    { key: 'a'.repeat(32), label: 'T7', title: '给 demo-app 加登录页', kind: 'topic', project: 'p1' },
    { key: 'b'.repeat(32), label: '', title: '管家', kind: 'butler', project: '' },
    { key: 'c'.repeat(32), label: '', title: '负责人', kind: 'lead', project: 'p1' },
    { key: 'd'.repeat(32), label: 'T9', title: '写周报', kind: 'topic', project: '' },
    { key: 'e'.repeat(32), label: 'T5', title: '张三 · 私聊', kind: 'proxy', project: '' },
  ];
  const models = [
    { harness: 'claude', harness_title: 'Claude Code', name: 'Opus 5.5' },
    { harness: 'kiro', harness_title: 'Kiro', name: 'Opus 5.5' },
    { harness: 'codex', harness_title: 'Codex', name: '' },
  ];
  const days = dates('2026-11-20', 10).map((d) => ({ ...day(d), t: [], m: [] }));
  const put = (date, t, m, f) => Object.assign(days.find((x) => x.date === date), f, { t, m });
  put('2026-11-28', [[0, 2, 300], [1, 3, 100]], [[0, 4, 380, 300, 250], [2, 1, 20, 10, 0]], { tasks: 5, topics: 2, tokens: 400, input: 310, cache: 250 });
  put('2026-11-29', [[0, 1, 50], [2, 1, 70], [3, 2, 0], [4, 1, 30]], [[1, 2, 120, 100, 50], [0, 1, 30, 20, 0], [2, 2, 0, 0, 0]], { tasks: 5, topics: 4, tokens: 150, input: 120, cache: 50, untracked: 2 });
  return { at: 0, first: '2026-11-22', topics, models, projects: [{ id: 'p1', title: 'demo-app 账号体系' }], days };
};

test('能选的日子：记录开始那天到今天；几段、一天、自定义，地址里的先', () => {
  const d = detailOf();
  const b = boundsOf(d.days, d.first);
  assert.deepEqual(b, { min: '2026-11-22', max: '2026-11-29' });
  assert.deepEqual(presetRange('today', b), { from: '2026-11-29', to: '2026-11-29', preset: 'today' });
  assert.deepEqual(presetRange(7, b), { from: '2026-11-23', to: '2026-11-29', preset: 7 });
  assert.deepEqual(presetRange(30, b), { from: '2026-11-22', to: '2026-11-29', preset: 30 }); // 记录开始之前的不算
  assert.deepEqual(customRange('2026-11-27', '2026-11-24', b), { from: '2026-11-24', to: '2026-11-27', preset: null }); // 颠倒的对调
  assert.equal(customRange('2026-10-01', '2026-10-05', b), null);
  const p = (s) => new URLSearchParams(s);
  assert.deepEqual(rangeOf(p('day=2026-11-25'), '7', b), { from: '2026-11-25', to: '2026-11-25', preset: null });
  assert.deepEqual(rangeOf(p('from=2026-11-24&to=2026-11-26'), '', b), { from: '2026-11-24', to: '2026-11-26', preset: null });
  assert.equal(rangeOf(p('days=30'), '', b).preset, 30); // 旧链接
  assert.equal(rangeOf(p(''), '7', b).preset, 7); // 上次选的
  assert.equal(rangeOf(p(''), '', b).preset, 'today'); // 第一次来：今天
  assert.equal(rangeOf(p('day=2026-13-40'), '', b).preset, 'today');
  assert.deepEqual(paramsOf({ from: '2026-11-25', to: '2026-11-25', preset: null }), { day: '2026-11-25' });
  assert.deepEqual(paramsOf({ from: '2026-11-24', to: '2026-11-26', preset: null }), { from: '2026-11-24', to: '2026-11-26' });
  assert.deepEqual(paramsOf(presetRange(90, b)), { r: '90' });
});

test('一天时：前一天、后一天挪到今天又是「今天」；图上画包着它的 14 天', () => {
  const d = detailOf();
  const b = boundsOf(d.days, d.first);
  const t = presetRange('today', b);
  assert.equal(stepDay(t, 1, b), null);
  assert.deepEqual(stepDay(t, -1, b), { from: '2026-11-28', to: '2026-11-28', preset: null });
  assert.equal(stepDay({ from: '2026-11-28', to: '2026-11-28', preset: null }, 1, b).preset, 'today');
  assert.equal(stepDay({ from: '2026-11-22', to: '2026-11-22', preset: null }, -1, b), null);
  assert.deepEqual(windowOf(t, b), { from: '2026-11-22', to: '2026-11-29' }); // 记录只有 8 天
  const wide = { min: '2026-09-01', max: '2026-11-29' };
  assert.deepEqual(windowOf({ from: '2026-11-01', to: '2026-11-01', preset: null }, wide), { from: '2026-10-25', to: '2026-11-07' });
  assert.deepEqual(windowOf({ from: '2026-11-28', to: '2026-11-28', preset: null }, wide), { from: '2026-11-16', to: '2026-11-29' });
  assert.deepEqual(windowOf(presetRange(7, wide), wide), { from: '2026-11-23', to: '2026-11-29' });
});

test('几天的合计：话题按明细去重，没有明细时一天照那天、几段照 Covey 算的', () => {
  const d = detailOf();
  const two = daysIn(d.days, '2026-11-28', '2026-11-29');
  const t = totalsOf(two, true);
  assert.deepEqual([t.tasks, t.tokens, t.topics, t.untracked, t.exactTopics], [10, 550, 5, 2, true]); // T7 两天都有，算一个
  assert.equal(totalsOf(two.map((x) => ({ ...x, t: [] })), false).exactTopics, false);
  assert.equal(totalsOf(two.slice(1).map((x) => ({ ...x, t: [] })), false).topics, 4);
  assert.equal(totalsOf(two.map((x) => ({ ...x, t: [] })), false, 3).topics, 3);
});

test('按话题、专项、模型、Harness 排：名字、灰字、链接', () => {
  const d = detailOf();
  const two = daysIn(d.days, '2026-11-28', '2026-11-29');
  const topics = rankTopics(d, two);
  assert.deepEqual(topics.map((r) => [r.label, r.title, r.tokens, r.tasks]), [
    ['T7', '给 demo-app 加登录页', 350, 3], ['', '管家', 100, 3], ['', 'demo-app 账号体系 · 负责人', 70, 1], ['T5', '代答 · 张三 · 私聊', 30, 1], ['T9', '写周报', 0, 2]]);
  assert.equal(topics[0].sub, 'demo-app 账号体系');
  assert.equal(topics[0].link, `/topics/${'a'.repeat(32)}`);
  assert.equal(topics[1].link, '/butler');
  assert.equal(topics[2].link, '/projects/p1/chat');
  const projects = rankProjects(d, two);
  assert.deepEqual(projects.map((r) => [r.title, r.sub, r.tokens, r.tasks, r.link]), [
    ['demo-app 账号体系', '2 个话题', 420, 4, '/projects/p1'], ['管家', '', 100, 3, '/butler'], ['代答', '1 个话题', 30, 1, null], ['未归入专项', '1 个话题', 0, 2, null]]);
  const models = rankModels(d, two);
  assert.deepEqual(models.map((r) => [r.title, r.sub, r.tokens, r.tasks]), [['Opus 5.5', 'Claude Code、Kiro', 530, 7], ['Codex 默认', '', 20, 3]]);
  assert.deepEqual(rankHarnesses(d, two).map((r) => [r.title, r.sub, r.tokens]), [['Claude Code', '缓存命中 78%', 410], ['Kiro', '缓存命中 50%', 120], ['Codex', '缓存命中 0%', 20]]);
  assert.equal(topModel(d, two[1]), 'Opus 5.5');
  assert.deepEqual(topicName({ key: '', label: '', title: '', kind: 'topic', project: '' }, []), { label: '', title: '未知话题' });
  assert.equal(topicLink({ key: '', label: '', title: '', kind: 'topic', project: '' }), null);
});

test('月历从周一排起；跨年的上一个月、下一个月', () => {
  const g = monthGrid(2026, 11);
  assert.equal(g[0].indexOf('2026-11-01'), 6); // 2026-11-01 是周日
  assert.equal(g.flat().filter(Boolean).length, 30);
  assert.ok(g.every((row) => row.length === 7));
  assert.deepEqual(shiftMonth(2026, 1, -1), [2025, 12]);
  assert.deepEqual(shiftMonth(2026, 12, 1), [2027, 1]);
});

test('用量明细快照：下标越界的格丢掉，认不得的种类当普通话题，旧 Covey 没推是 null', () => {
  const snap = {
    at: 5, first: '2026-11-28', topics: [{ key: 'k', label: 'T1', title: 'x', kind: 'weird', project: '' }], models: [{ harness: 'claude', name: 'Opus' }], projects: [{ id: '', title: 'no' }],
    days: [{ date: '2026-11-29', tasks: 2, tokens: 9, t: [[0, 2, 9], [3, 1, 1], ['x']], m: [[0, 2, 9, 5, 4], [1, 1, 1, 1, 1]] }, { date: 'bad' }],
  };
  const d = usageDetailFromSnapshot(snap);
  assert.equal(d.days.length, 1);
  assert.deepEqual(d.days[0].t, [[0, 2, 9]]);
  assert.deepEqual(d.days[0].m, [[0, 2, 9, 5, 4]]);
  assert.equal(d.topics[0].kind, 'topic');
  assert.equal(d.models[0].harness_title, 'claude');
  assert.equal(d.projects.length, 0);
  assert.equal(usageDetailFromSnapshot({}), null);
  assert.equal(usageDetailFromSnapshot(null), null);
});

test('话题数、任务数的刻度只取整数', () => {
  assert.deepEqual(niceTicks(7, 3, true), [0, 5, 10]);
  assert.deepEqual(niceTicks(2, 3, true), [0, 1, 2]);
  assert.deepEqual(niceTicks(40, 3, true), [0, 20, 40]);
});

test('评审补的边界：没有话题的任务不算话题数、不存在的日期不认、靠近记录开始那天的窗口往后补满 14 天', () => {
  const d = detailOf();
  d.topics.push({ key: '', label: '', title: '', kind: 'topic', project: '' });
  const day = { ...d.days.at(-1), t: [...d.days.at(-1).t, [5, 1, 10]] };
  assert.equal(totalsOf([day], true, null, d.topics).topics, 4); // 和那天的话题数一样
  assert.equal(totalsOf([day], true).topics, 5); // 不给话题表时照旧按格数
  const b = { min: '2026-02-01', max: '2026-11-29' };
  assert.equal(rangeOf(new URLSearchParams('day=2026-02-31'), '', b).preset, 'today');
  assert.equal(customRange('2026-04-31', '2026-05-02', b), null);
  assert.deepEqual(windowOf({ from: '2026-02-02', to: '2026-02-02', preset: null }, b), { from: '2026-02-01', to: '2026-02-14' });
  assert.deepEqual(windowOf({ from: '2026-02-02', to: '2026-02-02', preset: null }, { min: '2026-02-01', max: '2026-02-05' }), { from: '2026-02-01', to: '2026-02-05' });
});

test('用量页首帧等待明细就绪前渲染稳定高度占位，避免先画无拆分表再插入拆分块引起跳动', () => {
  const cv = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
  const page = readFileSync(join(cv, 'UsagePage.tsx'), 'utf8');
  assert.match(page, /const pending: boolean = detailLoading \|\| \(!detail && isLoading\);/u);
  assert.match(page, /className="us-skel"/u);
  const css = readFileSync(join(cv, 'usage.css'), 'utf8');
  assert.match(css, /\.us-skel\{min-height:420px\}/u);
});
