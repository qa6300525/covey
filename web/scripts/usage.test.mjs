// 用量页和看板「本周用量」的数（client/src/cv/usageData.ts）：node --test scripts/usage.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  axisText,
  buildStackLegend,
  cachePct,
  costText,
  dayWords,
  filterDaysByProvider,
  niceTicks,
  rangeLabel,
  shownDays,
  spanOf,
  sumDays,
  tokText,
  uncachedInput,
  weekWord,
  xTicks,
} from '../client/src/cv/usageData.ts';
import { usageFromSnapshot } from '../shared/usage.ts';

const day = (date, f = {}) => ({ date, tasks: 0, topics: 0, tokens: 0, input: 0, cache: 0, output: 0, untracked: 0, ...f });
const dates = (from, n) => Array.from({ length: n }, (_, i) => new Date(Date.parse(`${from}T00:00:00Z`) + i * 86400000).toISOString().slice(0, 10));

test('星期按日期本身算，和浏览器时区无关', () => {
  assert.equal(weekWord('2026-11-21'), '周六');
  assert.equal(weekWord('2026-11-16'), '周一');
  assert.equal(dayWords('2026-11-20'), '11-20 周五');
  assert.equal(rangeLabel(1), '今天');
  assert.equal(rangeLabel(30), '30 天');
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

test('token 与美元金额的写法：浮窗、KPI 与坐标轴', () => {
  assert.deepEqual([0, 950, 8200, 51_000, 1_240_000, 12_400_000, 327_000_000, 2_634_207_066, 14_708_045_230].map(tokText),
    ['0', '950', '8.2K', '51K', '1.24M', '12.4M', '327M', '2.63B', '14.7B']);
  assert.equal(costText(0, false, 0), '$0');
  assert.equal(costText(0, false, 3), '未设单价');
  assert.equal(costText(0.004, true, 0), '<$0.01');
  assert.equal(costText(12.4, true, 0), '≈$12.40');
  assert.equal(costText(26922.3, true, 7477), '≈$26,922+');
  assert.deepEqual([0, 400, 1500, 20000].map((v) => axisText(v, 'cost')), ['$0', '$400', '$1.5K', '$20K']);
  assert.equal(uncachedInput({ input: 1000, cache: 700, cache_write: 100 }), 200);
});

test('纵轴刻度：步长 1、2、2.5、5 × 10 的幂，顶格不低于最大值', () => {
  assert.deepEqual(niceTicks(3_330_999_168), [0, 2e9, 4e9]);
  assert.deepEqual(niceTicks(2_851_540_307, 4), [0, 1e9, 2e9, 3e9]);
  assert.deepEqual(niceTicks(700, 3), [0, 250, 500, 750]);
  assert.deepEqual(niceTicks(0), [0]);
  assert.deepEqual([0, 5e8, 1e9, 2.5e9, 1.5e6, 2000].map((v) => axisText(v)), ['0', '500M', '1B', '2.5B', '1.5M', '2K']);
});

test('横轴：7 天每天都写；更长只写周一，排不下隔几个写', () => {
  const week = dates('2026-11-15', 7).map((d) => day(d));
  assert.deepEqual(xTicks(week, 3), [0, 1, 2, 3, 4, 5, 6]);
  const month = dates('2026-10-23', 30).map((d) => day(d));
  const mondays = xTicks(month, 10);
  assert.deepEqual(mondays.map((i) => month[i].date), ['2026-10-26', '2026-11-02', '2026-11-09', '2026-11-16']);
  assert.deepEqual(xTicks(month, 2).map((i) => month[i].date), ['2026-10-26', '2026-11-09']);
});

test('服务端读 Covey 的快照：兼容旧快照，并解析模型/渠道分摊、今天与单价目录', () => {
  assert.equal(usageFromSnapshot(null), null);
  assert.equal(usageFromSnapshot({ days: 7, tasks: 3, daily: [] }), null);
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

  // 新版带 today、daily_details、models、providers 与 pricing_catalog
  const rich = usageFromSnapshot({
    at: 1795269500,
    history: {
      days: [day('2026-11-21', { tasks: 5, topics: 2, tokens: 1000, input: 900, cache: 700, output: 100 })],
      daily_details: [{
        date: '2026-11-21',
        cache_write: 50,
        cost_usd: 12.5,
        unpriced: 1,
        stopped: 1,
        retried_ok: 2,
        by_model: { 'claude-opus-5.5': { tasks: 4, tokens: 900, cost_usd: 12.5 } },
        by_provider: { 'maso-cowork': { tasks: 4, tokens: 900, cost_usd: 12.5 }, 'llmgw-sso': { tasks: 1, tokens: 100, cost_usd: 0 } },
        by_provider_model: { 'maso-cowork': { 'claude-opus-5.5': { tasks: 4, tokens: 900, cost_usd: 12.5 } } },
      }],
      today: {
        days: 1,
        since: '2026-11-21',
        tasks: 5,
        topics: 2,
        tokens: 1000,
        input: 900,
        cache: 700,
        output: 100,
        untracked: 0,
        cost_usd: 12.5,
        unpriced: 1,
        stopped: 1,
        retried_ok: 2,
        harnesses: [],
        models: [{ key: 'claude-opus-5.5', title: 'Claude Opus 5.5', tasks: 4, tokens: 900, input: 800, cache: 700, cache_write: 50, output: 100, untracked: 0, cost_usd: 12.5, unpriced: 0, stopped: 0, retried_ok: 2, timed_tasks: 4, tps: 52.3, ttft_s: 6.4, price_source: 'builtin', rate: { input: 5, output: 25, cache_read: 0.5, cache_write: 6.25 } }],
        providers: [{ key: 'maso-cowork', title: 'MASO Cowork', tasks: 4, tokens: 900, input: 800, cache: 700, cache_write: 50, output: 100, untracked: 0, cost_usd: 12.5, unpriced: 0, stopped: 0, retried_ok: 2, timed_tasks: 4, tps: 52.3, ttft_s: 6.4, models: [{ key: 'claude-opus-5.5', title: 'Claude Opus 5.5', tasks: 4, tokens: 900, input: 800, cache: 700, cache_write: 50, output: 100, untracked: 0, cost_usd: 12.5, unpriced: 0, stopped: 0, retried_ok: 2, timed_tasks: 4, tps: 52.3, ttft_s: 6.4 }] }],
      },
      spans: [],
      pricing_catalog: [{ key: 'claude-opus-5.5', title: 'Claude Opus 5.5', vendor: 'anthropic', tasks: 4, tokens: 900, cost_usd: 12.5, source: 'builtin', rate: { input: 5, output: 25, cache_read: 0.5, cache_write: 6.25 }, builtin_rate: { input: 5, output: 25, cache_read: 0.5, cache_write: 6.25 } }],
      first: '2026-11-21',
    },
  });
  assert.equal(rich.spans[0].days, 1);
  assert.equal(rich.spans[0].cost_usd, 12.5);
  assert.equal(rich.spans[0].models[0].tps, 52.3);
  assert.equal(rich.days[0].cost_usd, 12.5);
  assert.equal(rich.pricingCatalog.length, 1);

  const filtered = filterDaysByProvider(rich.days, 'maso-cowork');
  assert.equal(filtered[0].tokens, 900);
  assert.equal(filtered[0].cost_usd, 12.5);
  assert.equal(filtered[0].by_model['claude-opus-5.5'].tokens, 900);
  assert.equal(rich.spans[0].providers[0].models.length, 1);

  const legend = buildStackLegend(rich.spans[0].models, 'model');
  assert.equal(legend.length, 1);
  assert.equal(legend[0].title, 'Claude Opus 5.5');
});
