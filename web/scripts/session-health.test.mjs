// 会话状态（client/src/cv/sessionHealth.ts，数据约定 v47 / v74）：圆环、水位、构成、实测效率与精简文案。跑：npm run test:session
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { healthView, nextWords, signedWan, wan, when } from '../client/src/cv/sessionHealth.ts';

// 2026-11-29 12:00（上海）
const NOW = Date.parse('2026-11-29T12:00:00+08:00') / 1000;
const at = (d, h, m = 0) => Date.parse(`2026-${d}T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00+08:00`) / 1000;

const butler = (more = {}, next = { code: 'below', what: 'none', when: '' }) => ({
  kind: 'butler',
  context: { used: 70_000, limit: 0 },
  session: {
    mode: 'compact', threshold: 150_000, turns: 88, started_at: at('11-27', 0, 25), started_why: 'prev_failed',
    compactions: 9, compacted_at: at('11-29', 11, 22), tokens: 67_295, ended_at: at('11-29', 11, 48), next, ...more,
  },
});
const lead = (more = {}, next = { code: 'below', what: 'none', when: '' }, limit = 1_000_000) => ({
  kind: 'lead',
  context: { used: 243_000, limit },
  session: {
    mode: 'window', threshold: 0, turns: 3, started_at: at('11-29', 10, 28), started_why: 'tokens', compactions: 0,
    compacted_at: null, tokens: 420_000, ended_at: at('11-29', 11, 43), window: limit || undefined, idle_reset: 86400, next, ...more,
  },
});
const topic = (more = {}, next = { code: 'below', what: 'none', when: '' }, limit = 1_000_000) => ({
  kind: 'topic',
  number: 42,
  context: { used: 529_000, limit },
  session: {
    mode: 'window', threshold: 0, turns: 12, started_at: at('11-29', 10, 12), started_why: '', compactions: 0,
    compacted_at: null, tokens: 529_000, ended_at: at('11-29', 11, 48),
    metrics: { cache_hit: 82.1, delta: 42_000, session_total: 5_700_000, memory_count: 14 },
    breakdown: {
      estimated: true, total: 529_000,
      items: [
        { key: 'tools', tokens: 270_000, pct: 51 },
        { key: 'chat', tokens: 140_000, pct: 26 },
        { key: 'system', tokens: 75_000, pct: 14 },
        { key: 'rules', tokens: 44_000, pct: 9 },
      ],
    },
    next,
    ...more,
  },
});

test('数写成万与带正负号变化，时刻写今天、昨天、明天或日期', () => {
  assert.equal(wan(67_295), '6.7 万');
  assert.equal(wan(150_000), '15 万');
  assert.equal(wan(288_088), '28.8 万');
  assert.equal(wan(900), '900');
  assert.equal(wan(0), '0');
  assert.equal(signedWan(18_000), '+1.8 万');
  assert.equal(signedWan(-192_000), '-19.2 万');
  assert.equal(signedWan(0), '0');
  assert.equal(when(at('11-29', 11, 22), NOW), '今天 11:22');
  assert.equal(when(at('11-28', 23, 10), NOW), '昨天 23:10');
  assert.equal(when(at('11-30', 11, 43), NOW), '明天 11:43');
  assert.equal(when(at('11-27', 0, 25), NOW), '11-27 00:25');
});

test('管家：圆环按压缩线算，看上一轮结束时的数；精简水位和三行摘要', () => {
  const v = healthView(butler(), NOW);
  assert.equal(v.line, 150_000);
  assert.equal(v.used, 67_295);
  assert.equal(v.tone, 'calm');
  assert.equal(v.short, '6.7 万');
  assert.equal(v.head, '会话 · 管家');
  assert.equal(v.hero.usedText, '6.7 万');
  assert.equal(v.hero.denText, '/ 压缩线 15 万');
  assert.equal(v.hero.rightText, '45% · 差 8.3 万');
  assert.equal(v.hero.showBar, true);
  assert.deepEqual(v.rows.map((r) => r.label), ['压缩', '会话', '下一轮']);
  assert.equal(v.rows[0].text, '9 次 · 今天 11:22');
  assert.equal(v.rows[1].text, '88 轮 · 11-27 00:25 起');
  assert.equal(v.rows[1].sub, '上轮异常新开');
  assert.deepEqual(v.rows[2], { label: '下一轮', text: '继续 · 达 15 万 空闲压缩' });
  assert.equal(v.title, '上下文 6.7 万 / 压缩线 15 万 · 继续 · 达 15 万 空闲压缩');
});

test('颜色只表示状态：过七成 near，下一轮要压缩是 due，正在压是 now，刚压过是 fresh', () => {
  assert.equal(healthView(butler({ tokens: 120_000 }), NOW).tone, 'near');
  const due = healthView(butler({ tokens: 160_000 }, { code: 'idle', what: 'compact', when: 'idle' }), NOW);
  assert.equal(due.tone, 'due');
  assert.equal(due.pct, 1);
  assert.equal(due.hero.rightText, '超出 1 万');
  assert.equal(due.rows[2].text, '空闲后压缩');
  assert.equal(healthView(butler({}, { code: 'compacting', what: 'compact', when: 'now' }), NOW).tone, 'now');
  const fresh = healthView(butler({ tokens: 171_000 }, { code: 'compacted', what: 'none', when: '' }), NOW);
  assert.equal(fresh.tone, 'fresh');
  assert.equal(fresh.pct, 0);
  assert.equal(fresh.short, '已压缩');
  assert.equal(fresh.hero.rightText, '压缩前 · 下轮更新');
  assert.equal(fresh.hero.showBar, false);
  assert.equal(fresh.rows[2].text, '继续 · 今天 11:22 已压');
});

test('在跑时看此刻上下文；压缩线是 0 时按窗口画，未知窗口画虚线环且不编造百分比', () => {
  const running = healthView(butler({ ended_at: null }, { code: 'running', what: 'none', when: 'after_turn' }), NOW);
  assert.equal(running.used, 70_000);
  assert.equal(running.rows[2].text, '本轮在做');
  const off = healthView({ ...butler({ threshold: 0 }, { code: 'off', what: 'none', when: '' }), context: { used: 70_000, limit: 200_000 } }, NOW);
  assert.equal(off.line, 200_000);
  assert.equal(off.hero.denText, '/ 窗口 20 万');
  assert.equal(off.rows[2].text, '继续 · 自动压缩已关');
  const blind = healthView(butler({ threshold: 0 }, { code: 'off', what: 'none', when: '' }), NOW);
  assert.equal(blind.line, 0);
  assert.equal(blind.pct, 0);
  assert.equal(blind.tone, 'unknown');
  assert.equal(blind.hero.denText, '');
  assert.equal(blind.hero.rightText, '窗口未知');
  assert.equal(blind.hero.showBar, false);
});

test('负责人：与普通话题对齐走窗口与原生自动压缩，同时保留 24h 空闲/换模型新开与旧版快照兼容', () => {
  const v = healthView(lead(), NOW);
  assert.equal(v.head, '会话 · 负责人');
  assert.equal(v.line, 1_000_000);
  assert.equal(v.tone, 'calm');
  assert.equal(v.hero.denText, '/ 窗口 100 万');
  assert.equal(v.hero.rightText, '42% · 剩 58 万');
  assert.equal(v.hero.note, undefined);
  assert.equal(v.rows[0].text, '未压缩 · 原生自动');
  assert.equal(v.rows[1].text, '3 轮 · 今天 10:28 起');
  assert.equal(v.rows[1].sub, '上下文超限新开');
  assert.equal(v.rows[2].text, '继续当前会话');
  assert.equal(v.rows[2].sub, '空闲 24h（明天 11:43 后）也会新开');

  // 小窗口（如 Codex 25.8 万）：按真实窗口展示，高水位带 24h 空闲提示
  const smallHigh = healthView(lead({ tokens: 180_000 }, { code: 'window_high', what: 'none', when: '' }, 258_400), NOW);
  assert.equal(smallHigh.line, 258_400);
  assert.equal(smallHigh.tone, 'due');
  assert.equal(smallHigh.hero.denText, '/ 窗口 25.8 万');
  assert.equal(smallHigh.rows[2].text, '继续 · 接近窗口上限');
  assert.equal(smallHigh.rows[2].sub, '空闲 24h（明天 11:43 后）也会新开');

  // 未知窗口（如 Antigravity）：虚线环不编造百分比，保留 24h 空闲提示
  const unknownWin = healthView(lead({ tokens: 216_000, window: undefined }, { code: 'below', what: 'none', when: '' }, 0), NOW);
  assert.equal(unknownWin.tone, 'unknown');
  assert.equal(unknownWin.hero.rightText, '窗口未知');
  assert.equal(unknownWin.rows[2].text, '继续当前会话');
  assert.equal(unknownWin.rows[2].sub, '空闲 24h（明天 11:43 后）也会新开');

  // 兼容旧版 Covey 推来的 mode=rebuild 快照
  const legacy = healthView(lead({ mode: 'rebuild', threshold: 300_000, tokens: 288_088 }), NOW);
  assert.equal(legacy.hero.denText, '/ 新开线 30 万');
  assert.equal(legacy.rows[0].text, '不压缩 · 超 30 万 新开');
  assert.equal(legacy.rows[1].sub, '超 30 万 新开');
  assert.equal(legacy.rows[2].text, '继续 · 超 30 万 新开');
});

test('负责人下一轮新开的原因（空闲超 24h、换模型，以及旧版快照超阈值兼容）', () => {
  const s = lead().session;
  assert.equal(nextWords({ ...s, next: { code: 'idle_day', what: 'rebuild', when: 'before_turn' } }, NOW).text, '下轮新开 · 空闲超 24h');
  assert.deepEqual(nextWords({ ...s, next: { code: 'model', what: 'rebuild', when: 'before_turn', before: 'Opus 5.5', after: 'Sonnet 5.5' } }, NOW),
    { text: '下轮新开 · 已换模型', sub: 'Opus 5.5 → Sonnet 5.5' });
  assert.equal(healthView(lead({}, { code: 'idle_day', what: 'rebuild', when: 'before_turn' }), NOW).tone, 'due');
  assert.equal(nextWords({ ...s, mode: 'rebuild', threshold: 300_000, tokens: 310_000, next: { code: 'tokens', what: 'rebuild', when: 'before_turn' } }, NOW).text, '下轮新开 · 超 30 万');
});

test('普通话题：对齐窗口、渲染构成和实测效率；无窗口上限时按当前上下文 100% 占比展示', () => {
  const v = healthView(topic(), NOW);
  assert.equal(v.head, '会话 · T42');
  assert.equal(v.line, 1_000_000);
  assert.equal(v.tone, 'calm');
  assert.equal(v.hero.denText, '/ 窗口 100 万');
  assert.equal(v.hero.rightText, '53% · 剩 47.1 万');
  assert.equal(v.breakdown.length, 4);
  assert.equal(v.breakdown[0].label, '工具输出');
  assert.equal(v.breakdown[0].tokens, '27 万');
  assert.equal(v.breakdown[3].note, '14 条');
  assert.deepEqual(v.metrics, [
    { label: '缓存命中', value: '82.1%' },
    { label: '上轮', value: '+4.2 万' },
    { label: '累计', value: '570 万' },
  ]);
  assert.equal(v.rows[0].text, '未压缩 · 原生自动');
  assert.equal(v.rows[2].text, '继续当前会话');

  const high = healthView(topic({ tokens: 750_000 }, { code: 'window_high', what: 'none', when: '' }), NOW);
  assert.equal(high.tone, 'due');
  assert.equal(high.rows[2].text, '继续 · 接近窗口上限');

  const agy = healthView(topic({ tokens: 214_000 }, { code: 'below', what: 'none', when: '' }, 0), NOW);
  assert.equal(agy.tone, 'unknown');
  assert.equal(agy.hero.rightText, '窗口未知');
  assert.equal(agy.hero.showBar, true);
  assert.equal(agy.hero.fillPct, 1);
  assert.equal(agy.breakdown[0].pct, 51);

  const exactLine = healthView(butler({ tokens: 150_000 }), NOW);
  assert.equal(exactLine.hero.rightText, '100% · 已达压缩线');
  const exactWin = healthView(topic({ tokens: 1_000_000 }), NOW);
  assert.equal(exactWin.hero.rightText, '100% · 已达上限');

  const fallbackWin = healthView({ ...topic({ window: 1_000_000 }, { code: 'below', what: 'none', when: '' }, 0), context: null }, NOW);
  assert.equal(fallbackWin.line, 1_000_000);
  assert.equal(fallbackWin.hero.denText, '/ 窗口 100 万');
  assert.equal(fallbackWin.hero.rightText, '53% · 剩 47.1 万');
});

test('没有 session（旧 Covey、还没跑过一轮）：不画', () => {
  assert.equal(healthView({ kind: 'butler', context: { used: 1, limit: 0 } }, NOW), null);
  assert.equal(healthView({ kind: 'topic', context: { used: 1, limit: 0 } }, NOW), null);
});

test('服务端：接受 window / metrics / breakdown，形状不对不带，数值清洗与截短', async () => {
  const { sessionOf } = await import('../server/modules/workbench/workbench.shapes.ts');
  const good = topic().session;
  assert.deepEqual(sessionOf(good), good);
  assert.equal(sessionOf({ ...good, mode: 'other' }), undefined);
  assert.equal(sessionOf({ ...good, next: { code: 'x', what: 'boom', when: '' } }), undefined);
  assert.equal(sessionOf(null), undefined);
  const odd = sessionOf({
    ...butler().session,
    turns: -3, threshold: 'x', started_at: 0, tokens: 0, compacted_at: null, idle_reset: 86400,
    metrics: { cache_hit: 120, delta: -12_000, session_total: 0.4, memory_count: 3 },
    breakdown: {
      estimated: true, total: 100_000,
      items: [
        { key: 'bad', tokens: 1, pct: 1 },
        { key: 'chat', tokens: 0.3, pct: 1 },
        { key: 'tools', tokens: 60_000, pct: 60, residual: true },
        { key: 'tools', tokens: 10_000, pct: 10 },
      ],
    },
    next: { code: 'model'.repeat(10), what: 'rebuild', when: 'before_turn', before: 'Opus 5.5', after: 'Sonnet 5.5' },
  });
  assert.equal(odd.turns, 0);
  assert.equal(odd.threshold, 0);
  assert.equal(odd.started_at, null);
  assert.equal(odd.tokens, null);
  assert.equal(odd.idle_reset, 86400);
  assert.equal(odd.next.code.length, 24);
  assert.deepEqual([odd.next.before, odd.next.after], ['Opus 5.5', 'Sonnet 5.5']);
  assert.deepEqual(odd.metrics, { delta: -12_000, memory_count: 3 });
  assert.deepEqual(odd.breakdown, { estimated: true, total: 100_000, items: [{ key: 'tools', tokens: 60_000, pct: 60, residual: true }] });
});
