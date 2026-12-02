// 会话体检（client/src/cv/sessionHealth.ts，数据约定 v47）：圆环画多少、什么颜色，点开那几行写什么。跑：npm run test:session
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { healthView, nextWords, wan, when } from '../client/src/cv/sessionHealth.ts';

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
const lead = (more = {}, next = { code: 'below', what: 'none', when: '' }) => ({
  kind: 'lead',
  context: { used: 243_000, limit: 1_000_000 },
  session: {
    mode: 'rebuild', threshold: 300_000, turns: 3, started_at: at('11-29', 10, 28), started_why: 'tokens', compactions: 0,
    compacted_at: null, tokens: 288_088, ended_at: at('11-29', 11, 43), idle_reset: 86400, next, ...more,
  },
});

test('数写成万，时刻写今天、昨天、明天或日期', () => {
  assert.equal(wan(67_295), '6.7 万');
  assert.equal(wan(150_000), '15 万');
  assert.equal(wan(288_088), '28.8 万');
  assert.equal(wan(900), '900');
  assert.equal(wan(0), '0');
  assert.equal(when(at('11-29', 11, 22), NOW), '今天 11:22');
  assert.equal(when(at('11-28', 23, 10), NOW), '昨天 23:10');
  assert.equal(when(at('11-30', 11, 43), NOW), '明天 11:43');
  assert.equal(when(at('11-27', 0, 25), NOW), '11-27 00:25');
});

test('管家：圆环按压缩线算，看上一轮结束时的数；离线还远是灰，点开四行', () => {
  const v = healthView(butler(), NOW);
  assert.equal(v.line, 150_000);
  assert.equal(v.used, 67_295);
  assert.equal(v.tone, 'calm');
  assert.equal(v.short, '6.7 万');
  assert.equal(v.head, '会话体检 · 管家');
  assert.deepEqual(v.rows.map((r) => r.label), ['上下文', '压缩', '会话', '下一轮']);
  assert.deepEqual(v.rows[0], { label: '上下文', text: '6.7 万 / 压缩线 15 万', aside: '还差 8.3 万' });
  assert.equal(v.rows[1].text, '这个会话压过 9 次 · 上次今天 11:22');
  assert.equal(v.rows[2].text, '11-27 00:25 新开 · 已 88 轮');
  assert.equal(v.rows[2].sub, '新开原因：上一轮没正常结束（停住或被停止）');
  assert.deepEqual(v.rows[3], { label: '下一轮', text: '不压缩，接着用这个会话', sub: '哪一轮结束时到了 15 万，就在空闲时压缩' });
  assert.equal(v.title, '上下文 6.7 万 / 压缩线 15 万 · 不压缩，接着用这个会话');
});

test('颜色只表示状态：过七成靛，下一轮要压缩是 due，正在压是 now，刚压过是 fresh（不画用量）', () => {
  assert.equal(healthView(butler({ tokens: 120_000 }), NOW).tone, 'near');
  const due = healthView(butler({ tokens: 160_000 }, { code: 'idle', what: 'compact', when: 'idle' }), NOW);
  assert.equal(due.tone, 'due');
  assert.equal(due.pct, 1);
  assert.equal(due.rows[0].aside, '过了 1 万');
  assert.equal(due.rows[3].text, '空闲一会儿后在后台压缩');
  assert.equal(healthView(butler({}, { code: 'compacting', what: 'compact', when: 'now' }), NOW).tone, 'now');
  const fresh = healthView(butler({ tokens: 171_000 }, { code: 'compacted', what: 'none', when: '' }), NOW);
  assert.equal(fresh.tone, 'fresh');
  assert.equal(fresh.pct, 0);
  assert.equal(fresh.short, '已压缩');
  assert.equal(fresh.rows[0].sub, '这是压缩前的，压缩后多大下一轮才知道');
  assert.equal(fresh.rows[3].sub, '两轮之间已在 今天 11:22 压缩过');
});

test('在跑时看这一轮此刻的上下文；压缩线是 0 时圆环按窗口画，不知道窗口就只写用了多少', () => {
  const running = healthView(butler({ ended_at: null }, { code: 'running', what: 'none', when: 'after_turn' }), NOW);
  assert.equal(running.used, 70_000);
  assert.equal(running.rows[3].sub, '结束时上下文到 15 万，就在空闲时压缩');
  const off = healthView({ ...butler({ threshold: 0 }, { code: 'off', what: 'none', when: '' }), context: { used: 70_000, limit: 200_000 } }, NOW);
  assert.equal(off.line, 200_000);
  assert.equal(off.rows[0].text, '6.7 万 / 窗口 20 万');
  assert.equal(off.rows[1].sub, '压缩线设成 0，两轮之间不压缩');
  const blind = healthView(butler({ threshold: 0 }, { code: 'off', what: 'none', when: '' }), NOW);
  assert.equal(blind.line, 0);
  assert.equal(blind.pct, 0);
  assert.deepEqual(blind.rows[0], { label: '上下文', text: '6.7 万' });
});

test('负责人：新开线 30 万，比窗口小时按新开线；比窗口大时按窗口', () => {
  const v = healthView(lead(), NOW);
  assert.equal(v.head, '会话体检 · 负责人');
  assert.equal(v.tone, 'near');
  assert.deepEqual(v.rows[0], { label: '上下文', text: '28.8 万 / 新开线 30 万', aside: '还差 1.2 万', sub: '模型窗口 100 万' });
  assert.equal(v.rows[1].text, '负责人不压缩');
  assert.equal(v.rows[2].text, '今天 10:28 新开 · 已 3 轮');
  assert.equal(v.rows[2].sub, '新开原因：上一个会话结束时超过 30 万');
  assert.equal(v.rows[3].text, '接着用这个会话');
  assert.equal(v.rows[3].sub, '这一轮结束时超过 30 万，下一轮就新开；空闲超过 24 小时（明天 11:43 后）也新开');
  const small = healthView({ ...lead(), context: { used: 150_000, limit: 200_000 } }, NOW);
  assert.equal(small.line, 200_000);
  assert.equal(small.rows[0].text, '28.8 万 / 窗口 20 万');
});

test('负责人下一轮新开的三种原因', () => {
  const s = lead().session;
  assert.deepEqual(nextWords({ ...s, tokens: 310_000, next: { code: 'tokens', what: 'rebuild', when: 'before_turn' } }, NOW),
    { text: '下一轮新开会话', sub: '上一轮结束时 31 万，过了新开线 30 万' });
  assert.equal(nextWords({ ...s, next: { code: 'idle_day', what: 'rebuild', when: 'before_turn' } }, NOW).sub, '空闲超过 24 小时，缓存早没了，新开不多花');
  assert.equal(nextWords({ ...s, next: { code: 'model', what: 'rebuild', when: 'before_turn', before: 'Opus 5.5', after: 'Sonnet 5.5' } }, NOW).sub,
    '换了模型（Opus 5.5 → Sonnet 5.5）');
  assert.equal(healthView(lead({}, { code: 'tokens', what: 'rebuild', when: 'before_turn' }), NOW).tone, 'due');
});

test('没有 session（旧 Covey、还没跑过一轮）或不是管家和负责人：不画', () => {
  assert.equal(healthView({ kind: 'butler', context: { used: 1, limit: 0 } }, NOW), null);
  assert.equal(healthView({ ...lead(), kind: 'topic' }, NOW), null);
});

test('服务端：形状不对不带；数取非负整数，时刻没有是 null，字截短', async () => {
  const { sessionOf } = await import('../server/modules/workbench/workbench.v4.ts');
  const good = butler().session;
  assert.deepEqual(sessionOf(good), { ...good, tokens: 67_295 });
  assert.equal(sessionOf({ ...good, mode: 'other' }), undefined);
  assert.equal(sessionOf({ ...good, next: { code: 'x', what: 'boom', when: '' } }), undefined);
  assert.equal(sessionOf(null), undefined);
  const odd = sessionOf({ ...good, turns: -3, threshold: 'x', started_at: 0, tokens: 0, compacted_at: null, idle_reset: 86400,
    next: { code: 'model'.repeat(10), what: 'rebuild', when: 'before_turn', before: 'Opus 5.5', after: 'Sonnet 5.5' } });
  assert.equal(odd.turns, 0);
  assert.equal(odd.threshold, 0);
  assert.equal(odd.started_at, null);
  assert.equal(odd.tokens, null);
  assert.equal(odd.idle_reset, 86400);
  assert.equal(odd.next.code.length, 24);
  assert.deepEqual([odd.next.before, odd.next.after], ['Opus 5.5', 'Sonnet 5.5']);
});
