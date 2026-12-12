// 专项报告页（T533 方案 A）的数据：npm run test:report
// 轮次起止往回推、连着几轮合成一段、时间轴分组、预计 vs 实际的结论。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildReport, ticks } from '../client/src/cv/reportData.ts';
import { defaultWindow, doneMarks, firstSentence, groupLanes, laneTip, phoneDefault, phoneWindows, PLAN_EXPLAIN, PLAN_PREVIEW, planDeltaText, planMins, planSummary, segments, selectPlanList, timelineFoldLabel, windows } from '../client/src/cv/reportView.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

const NOW = 1_800_000_000;
const H = 3600;
let seq = 0;
const turn = (key, number, f) => ({
  topic_key: key, number, title: `话题${number}`, kind: 'topic', harness: 'claude', seq: ++seq, role: 'agent', status: 'done',
  started_at: f.e, ended_at: f.e, seconds: 0, usage: null, artifacts: 0, artifact: null, estimate_seconds: null, head: null, ...f,
});
const topic = (key, number, state) => ({ key, number, title: `话题${number}`, state, joined_at: null });

test('历史里来的轮次开始和结束同一刻：按用时往回推，不缩成一个点', () => {
  const rep = { project_key: 'p', turns: [turn('a', 1, { e: NOW - H, seconds: 600 })], questions: [] };
  const m = buildReport(rep, [topic('a', 1, '做完')], undefined, NOW, NOW - 10 * H);
  const r = m.lanes.find((l) => l.key === 'a').rounds[0];
  assert.equal(r.e - r.s, 600);
});

test('隔不到 3 分钟的几轮合成一段，没做成的单独一段', () => {
  const r = (s, e, failed = false) => ({ s, e, failed, live: false, hold: false });
  const segs = segments([r(0, 100), r(150, 300), r(500, 600), r(610, 700, true)]);
  assert.deepEqual(segs.map((g) => [g.s, g.e, g.k, g.failed]), [[0, 300, 2, false], [500, 600, 1, false], [610, 700, 1, true]]);
});

test('时间轴分组：在做的总在，做完的按最近动静，窗口外的归更早，停掉没跑成的单列', () => {
  const rep = {
    project_key: 'p',
    turns: [
      turn('run', 1, { e: NOW, status: 'running', started_at: NOW - 600 }),
      turn('d1', 2, { e: NOW - 2 * H, seconds: 300 }),
      turn('d2', 3, { e: NOW - H, seconds: 300 }),
      turn('old', 4, { e: NOW - 30 * H, seconds: 300 }),
      turn('stop', 5, { e: NOW - 3 * H, status: 'failed' }),
    ],
    questions: [],
  };
  const topics = [topic('run', 1, '在做'), topic('d1', 2, '做完'), topic('d2', 3, '做完'), topic('old', 4, '做完'), topic('stop', 5, '已停止'), topic('none', 6, '已停止')];
  const m = buildReport(rep, topics, undefined, NOW, NOW - 40 * H);
  const w = windows(m.t0, NOW)[0];
  assert.equal(w.key, '24h');
  const g = groupLanes(m.lanes, w);
  assert.deepEqual(g.live.map((l) => l.label), ['T1']);
  assert.deepEqual(g.done.map((l) => l.label), ['T3', 'T2']);
  assert.deepEqual(g.older.map((l) => l.label), ['T4']);
  assert.deepEqual(g.idle.map((l) => l.label).sort(), ['T5', 'T6']);
  assert.ok(windows(m.t0, NOW).some((o) => o.key === 'all'), '跨了一天以上才有“全部”');
});

test('预计 vs 实际：明显超出要差 10 分钟且 20%，按超出排，原因取超得最多那一轮回答的第一句', () => {
  const rep = {
    project_key: 'p',
    turns: [
      turn('big', 1, { e: NOW - 5 * H, seconds: 1200, estimate_seconds: 1200 }),
      turn('big', 1, { e: NOW - 4 * H, seconds: 4800, estimate_seconds: 2100, head: '## 看板清单的 11 条全部改完，已部署上线。下面是细节' }),
      turn('mid', 2, { e: NOW - 3 * H, seconds: 3000, estimate_seconds: 2000 }),
      turn('small', 3, { e: NOW - 2 * H, seconds: 900, estimate_seconds: 600 }),
      turn('early', 4, { e: NOW - H, seconds: 1200, estimate_seconds: 2400 }),
      turn('none', 5, { e: NOW - H, seconds: 300 }),
    ],
    questions: [],
  };
  const topics = ['big', 'mid', 'small', 'early', 'none'].map((k, i) => topic(k, i + 1, '做完'));
  const s = planSummary(buildReport(rep, topics, undefined, NOW, NOW - 10 * H));
  assert.deepEqual(s.over.map((r) => r.lane.label), ['T1', 'T2']);
  assert.deepEqual(s.under.map((r) => r.lane.label), ['T4']);
  assert.deepEqual(s.within.map((r) => r.lane.label), ['T3'], '多 5 分钟不点名');
  assert.deepEqual(s.never.map((l) => l.label), ['T5']);
  assert.equal(s.over[0].worst.n, 2);
  assert.equal(s.over[0].why, '看板清单的 11 条全部改完，已部署上线。');
  assert.equal(s.overSec, 2700 + 1000);
});

test('第一句：去掉 Markdown 记号，太长截到 60 字', () => {
  assert.equal(firstSentence('**网页设置页**已经上线，线上验收通过。最后…'), '网页设置页已经上线，线上验收通过。');
  assert.equal(firstSentence(null), '');
  assert.equal(firstSentence('字'.repeat(80)).length, 60);
});

test('一打开看哪一段（T971）：最近 24 小时里有话题动过就看它；都是更早做完的（闲了一天以上）就看全部，不先给一片空的时间轴', () => {
  const opts = windows(NOW - 40 * H, NOW);
  const lane = (key, s, e, extra = {}) => ({ key, label: key, title: key, lead: false, state: '做完', rounds: [{ s, e, failed: false, live: false, hold: false }], waits: [], ...extra });
  assert.equal(defaultWindow([lane('a', NOW - 30 * H, NOW - 29 * H)], opts), 'all');
  assert.equal(defaultWindow([lane('a', NOW - 30 * H, NOW - 29 * H), lane('b', NOW - 2 * H, NOW - H)], opts), '24h');
  assert.equal(defaultWindow([lane('a', NOW - 3 * H, NOW - 2 * H)], windows(NOW - 5 * H, NOW)), '24h');  // 开张不到一天：没有“全部”
});

test('协作事件行（role=event）即使 status=running 也不记为运行中轮次', () => {
  const rep = {
    project_key: 'p',
    turns: [
      turn('a', 1, { e: NOW - 60, started_at: NOW - 600, role: 'event', status: 'running', seconds: 10 }),
      turn('b', 2, { e: NOW, started_at: NOW - 300, role: 'agent', status: 'running' }),
    ],
    questions: [],
  };
  const m = buildReport(rep, [topic('a', 1, '已停止'), topic('b', 2, '在做')], undefined, NOW, NOW - 10 * H);
  assert.equal(m.lanes.find((l) => l.key === 'a').rounds[0].live, false);
  assert.equal(m.lanes.find((l) => l.key === 'b').rounds[0].live, true);
});

test('手动停止的轮次（stopped / cancelled）不计入交付和工时超支，且该话题在时间轴归入停止组而非做完组', () => {
  const rep = {
    project_key: 'p',
    questions: [],
    turns: [
      turn('a', 1, { e: NOW - 3 * H, seconds: 600, estimate_seconds: 600, artifacts: 1 }),
      turn('a', 1, { e: NOW - 2 * H, seconds: 3 * H, estimate_seconds: 600, artifacts: 2, status: 'stopped' }),
      turn('a', 1, { e: NOW - H, seconds: 4 * H, estimate_seconds: 600, artifacts: 2, status: 'cancelled' }),
    ],
  };
  const m = buildReport(rep, [topic('a', 1, '已停止')], undefined, NOW, NOW - 10 * H);
  const lane = m.lanes.find((l) => l.key === 'a');
  assert.equal(lane.delivered.length, 1, '手动停掉的轮次（stopped/cancelled）带的产物不算交付');
  const plan = m.plans.find((p) => p.key === 'a');
  assert.deepEqual([plan.plan, plan.act], [600, 600], '预计和实际只比较未手动停止的轮次');
  assert.equal(planSummary(m).over.length, 0);
  const g = groupLanes(m.lanes, windows(m.t0, NOW)[0]);
  assert.deepEqual(g.done.map((l) => l.key), [], '手动停止话题不得归入做完组');
  assert.deepEqual(g.idle.map((l) => l.key), ['a'], '手动停止话题归入停止组');
});

test('跨周时间轴刻度：按跨度与最大格数选择 2d/3d/5d/7d/14d 步长，短跨度保持小时级', () => {
  const D = 86400;
  const t1 = 1_800_000_000;
  const wide16d = ticks(t1 - 16 * D, t1);
  assert.ok(wide16d.length <= 6, `宽屏 16 天刻度数 ${wide16d.length}`);
  assert.equal(wide16d[1] - wide16d[0], 3 * D);
  const narrow16d = ticks(t1 - 16 * D, t1, 4);
  assert.ok(narrow16d.length <= 4, `窄屏 16 天刻度数 ${narrow16d.length}`);
  assert.equal(narrow16d[1] - narrow16d[0], 5 * D);
  const span10d = ticks(t1 - 10 * D, t1);
  assert.equal(span10d[1] - span10d[0], 2 * D);
  const span60d = ticks(t1 - 60 * D, t1);
  assert.equal(span60d[1] - span60d[0], 14 * D);
  const span120d = ticks(t1 - 120 * D, t1, 6);
  assert.ok(span120d.length <= 6, `超长 120 天刻度数 ${span120d.length}`);
  const hours = ticks(t1 - 3 * H, t1);
  assert.equal(hours[1] - hours[0], 1800);
});

/* ---------- 手机端重构第 3 批：手机上的时间轴 ---------- */
test('手机时间范围：今天 / 7 天 / 全部三个常用的，跨不到的不列；其余每一天进「日期」面板（最近的在上，今天不重复）', () => {
  const D = 86400;
  const long = phoneWindows(NOW - 18 * D, NOW);
  assert.deepEqual(long.quick.map((w) => w.label), ['今天', '7 天', '全部']);
  assert.ok(long.days.length >= 17 && long.days.length <= 18, `日期 ${long.days.length} 天`);
  assert.ok(long.days[0].w0 > long.days[1].w0, '最近的一天在最上面');
  assert.ok(long.days.every((d) => d.w0 < long.quick[0].w0), '今天只在快捷项里');
  const short = phoneWindows(NOW - 3 * H, NOW);
  assert.ok(short.quick.length <= 2 && short.days.length <= 1, '不到一天的专项最多今天、7 天两个');
  const week = phoneWindows(NOW - 3 * D, NOW);
  assert.deepEqual(week.quick.map((w) => w.label), ['今天', '7 天']);
});

test('手机一打开看哪一段：今天有动静看今天，没有看 7 天，7 天也没有看全部', () => {
  const D = 86400;
  const t0 = NOW - 20 * D;
  const today = buildReport({ project_key: 'p', turns: [turn('a', 1, { e: NOW - 600, seconds: 300 })], questions: [] }, [topic('a', 1, '做完')], undefined, NOW, t0);
  assert.equal(phoneDefault(today.lanes, phoneWindows(t0, NOW)), 'today');
  const old = buildReport({ project_key: 'p', turns: [turn('a', 1, { e: NOW - 15 * D, seconds: 300 })], questions: [] }, [topic('a', 1, '做完')], undefined, NOW, t0);
  assert.equal(phoneDefault(old.lanes, phoneWindows(t0, NOW)), 'all');
});

test('做完的勾按时刻聚在一起：挨得近的几个（不到轨道宽 12%）合成一个（带个数），窗口外的不画；位置在 0–100 之间', () => {
  const m = buildReport({ project_key: 'p', turns: [
    turn('a', 1, { e: NOW - 120, seconds: 600 }), turn('b', 2, { e: NOW - 100, seconds: 600 }), turn('c', 3, { e: NOW - 12 * H, seconds: 600 }),
    turn('d', 4, { e: NOW - 40 * H, seconds: 600 }),
  ], questions: [] }, [topic('a', 1, '做完'), topic('b', 2, '做完'), topic('c', 3, '做完'), topic('d', 4, '做完')], undefined, NOW, NOW - 48 * H);
  const day = { key: '24h', label: '', w0: NOW - 24 * H, w1: NOW };
  const marks = doneMarks(m.lanes, day);
  assert.deepEqual(marks.map((x) => x.lanes.map((l) => l.key).sort()), [['c'], ['a', 'b']]);
  assert.ok(marks.every((x) => x.pct >= 0 && x.pct <= 100));
  assert.equal(marks[1].at, NOW - 100, '一堆里按最晚做完的那个');
  // 一串挨着做完的（每隔 1 小时一个，24 小时窗口里约 4%）：并成几个勾，相邻两个至少隔 12%，手机上勾和角标不叠
  const many = buildReport({ project_key: 'p', turns: Array.from({ length: 10 }, (_, i) => turn(`m${i}`, 10 + i, { e: NOW - (i + 1) * H, seconds: 60 })), questions: [] },
    Array.from({ length: 10 }, (_, i) => topic(`m${i}`, 10 + i, '做完')), undefined, NOW, NOW - 48 * H);
  const ms = doneMarks(many.lanes, day);
  assert.equal(ms.reduce((n, x) => n + x.lanes.length, 0), 10);
  for (let i = 1; i < ms.length; i += 1) assert.ok(ms[i].pct - ms[i - 1].pct >= 12, `第 ${i} 个勾离上一个 ${ms[i].pct - ms[i - 1].pct}%`);
});

test('点时间轴一行的小卡：写离点的位置最近的那一处（一段轮次的起止、做完、预计做完）', () => {
  const m = buildReport({ project_key: 'p', turns: [turn('a', 1, { e: NOW - 10 * H, seconds: 1800 }), turn('a', 2, { e: NOW - 600, seconds: 300 })], questions: [] },
    [topic('a', 1, '做完')], undefined, NOW, NOW - 24 * H);
  const lane = m.lanes.find((l) => l.key === 'a');
  const w = { key: '24h', label: '', w0: NOW - 24 * H, w1: NOW };
  assert.match(laneTip(lane, w, 40, NOW), /^T1 · 1 轮 · /u);
  assert.match(laneTip(lane, w, 100, NOW), /做完$/u);
  const empty = { ...lane, rounds: [], waits: [], due: null };
  assert.match(laneTip(empty, w, 50, NOW), /这段时间没有动静/u);
});

test('时间轴底部折叠行文案：自然简短日常中文且按时间窗口区分，零退役状态词', () => {
  assert.deepEqual(timelineFoldLabel('done', 34, '24h', false), { title: '其余做完的话题', countText: '34 个' });
  assert.deepEqual(timelineFoldLabel('done', 34, '24h', true), { title: '收起其余 34 个', countText: '' });
  assert.deepEqual(timelineFoldLabel('older', 66, '24h', false), { title: '更早做完的话题', countText: '66 个' });
  assert.deepEqual(timelineFoldLabel('older', 66, 'today', false), { title: '更早做完的话题', countText: '66 个' });
  assert.deepEqual(timelineFoldLabel('older', 66, 'd1796572800', false), { title: '其他时段做完的话题', countText: '66 个' });
  assert.deepEqual(timelineFoldLabel('idle', 11, '24h', false), { title: '已停止或未运行', countText: '11 个' });
  const joined = [
    timelineFoldLabel('done', 34, '24h', false),
    timelineFoldLabel('done', 34, '24h', true),
    timelineFoldLabel('older', 66, '24h', false),
    timelineFoldLabel('older', 66, 'd1796572800', false),
    timelineFoldLabel('idle', 11, '24h', false),
  ].map((x) => `${x.title}${x.countText}`).join(' ');
  assert.doesNotMatch(joined, /这段时间还做完|停掉或专项里没跑过|已完成/u);
});

test('预计 vs 实际通纸列表：大专项默认展示超出前 6 条，可展开、切换「超出 / 全部 / 提前」并按各自口径排序', () => {
  const turns = [];
  const topics = [];
  // 10 个超出（差值从 120 分到 30 分递减）
  for (let i = 0; i < 10; i += 1) {
    const key = `over_${i}`;
    const plan = 60 * 60;
    const act = plan + (120 - i * 10) * 60;
    topics.push(topic(key, 100 + i, '做完'));
    turns.push(turn(key, 100 + i, { e: NOW - (i + 1) * 600, seconds: act, estimate_seconds: plan, head: `超出原因 ${i}。` }));
  }
  // 4 个在预计内
  for (let i = 0; i < 4; i += 1) {
    const key = `in_${i}`;
    topics.push(topic(key, 200 + i, '做完'));
    turns.push(turn(key, 200 + i, { e: NOW - 8000 - i * 300, seconds: 42 * 60, estimate_seconds: 40 * 60 }));
  }
  // 8 个提前（省 80 分到 24 分）
  for (let i = 0; i < 8; i += 1) {
    const key = `under_${i}`;
    const plan = 100 * 60;
    const act = plan - (80 - i * 8) * 60;
    topics.push(topic(key, 300 + i, '做完'));
    turns.push(turn(key, 300 + i, { e: NOW - 12000 - i * 300, seconds: act, estimate_seconds: plan }));
  }
  // 3 个无预估
  for (let i = 0; i < 3; i += 1) {
    const key = `never_${i}`;
    topics.push(topic(key, 400 + i, '做完'));
    turns.push(turn(key, 400 + i, { e: NOW - 15000 - i * 300, seconds: 45, estimate_seconds: null }));
  }

  const sum = planSummary(buildReport({ project_key: 'big', turns, questions: [] }, topics, undefined, NOW, NOW - 24 * H));
  assert.deepEqual([sum.over.length, sum.within.length, sum.under.length, sum.never.length], [10, 4, 8, 3]);

  // 默认超出前 6 条，余下 4 条收进折叠行
  const def = selectPlanList(sum);
  assert.deepEqual(def.filters.map((f) => [f.key, f.label, f.count]), [['over', '超出', 10], ['all', '全部', 22], ['under', '提前', 8]]);
  assert.equal(def.activeFilter, 'over');
  assert.equal(def.shown.length, PLAN_PREVIEW);
  assert.equal(def.restCount, 4);
  assert.equal(def.shown[0].lane.label, 'T100');
  assert.equal(def.shown[5].lane.label, 'T105');
  assert.equal(def.foldTitle, '其余超出预计的话题');

  // 展开超出组：展示全部 10 条
  const exp = selectPlanList(sum, { filter: 'over', expanded: true });
  assert.equal(exp.shown.length, 10);
  assert.equal(exp.restCount, 4);

  // 切到提前：默认前 6 条，省得最多的排最前
  const under = selectPlanList(sum, { filter: 'under' });
  assert.equal(under.activeFilter, 'under');
  assert.equal(under.shown.length, PLAN_PREVIEW);
  assert.equal(under.restCount, 2);
  assert.equal(under.shown[0].lane.label, 'T300');
  assert.equal(under.foldTitle, '其余提前的话题');

  // 切到全部：按差值降序（超出在前、在预计内在中、提前在后）
  const all = selectPlanList(sum, { filter: 'all', expanded: true });
  assert.equal(all.shown.length, 22);
  assert.equal(all.shown[0].lane.label, 'T100');
  assert.equal(all.shown[21].lane.label, 'T300');
});

test('预计 vs 实际小专项适配与时长差值文案：按真实分布精简切页，空预估不画空列表', () => {
  assert.equal(planMins(0), '0 分');
  assert.equal(planMins(340 * 60), '340 分');
  assert.equal(planDeltaText(219 * 60), '+219 分');
  assert.equal(planDeltaText(-8 * 60), '-8 分');
  assert.equal(planDeltaText(12), '0 分');
  assert.match(PLAN_EXPLAIN, /跑满 1 分钟.*推进节奏/u);

  // 只有超出 + 在预计内：只给「超出 / 全部」，不出现空的「提前」
  const onlyOver = planSummary(buildReport({
    project_key: 's1',
    turns: [
      turn('a', 1, { e: NOW - H, seconds: 55 * 60, estimate_seconds: 30 * 60 }),
      turn('b', 2, { e: NOW - H, seconds: 22 * 60, estimate_seconds: 20 * 60 }),
    ],
    questions: [],
  }, [topic('a', 1, '做完'), topic('b', 2, '做完')], undefined, NOW, NOW - 6 * H));
  const vOver = selectPlanList(onlyOver);
  assert.deepEqual(vOver.filters.map((f) => f.key), ['over', 'all']);
  assert.equal(vOver.activeFilter, 'over');
  assert.equal(vOver.restCount, 0);

  // 全部在预计内：不画多余切页，直接展示全部
  const allWithin = planSummary(buildReport({
    project_key: 's2',
    turns: [
      turn('a', 1, { e: NOW - H, seconds: 22 * 60, estimate_seconds: 20 * 60 }),
      turn('b', 2, { e: NOW - H, seconds: 19 * 60, estimate_seconds: 20 * 60 }),
    ],
    questions: [],
  }, [topic('a', 1, '做完'), topic('b', 2, '做完')], undefined, NOW, NOW - 6 * H));
  const vWithin = selectPlanList(allWithin);
  assert.deepEqual(vWithin.filters, []);
  assert.equal(vWithin.activeFilter, 'all');
  assert.equal(vWithin.shown.length, 2);

  // 全是无预估话题：列表为空，无预估收进 never
  const onlyNever = planSummary(buildReport({
    project_key: 's3',
    turns: [turn('a', 1, { e: NOW - H, seconds: 40, estimate_seconds: null })],
    questions: [],
  }, [topic('a', 1, '做完')], undefined, NOW, NOW - 6 * H));
  const vNever = selectPlanList(onlyNever);
  assert.deepEqual([vNever.rows.length, vNever.filters.length, onlyNever.never.length], [0, 0, 1]);
});

test('预计 vs 实际用时排除还在跑和等你的未结束轮次：不误算成提前，也不误落进无预估话题', () => {
  // 1. 仅有一轮在跑（预计 60 分、才跑 10 分）和一轮等你（预计 60 分、已跑 10 分）：都不得计入提前或无预估
  const liveOnlyModel = buildReport({
    project_key: 'live-only',
    turns: [
      turn('run1', 1, { status: 'running', started_at: NOW - 600, ended_at: null, seconds: 600, estimate_seconds: 3600 }),
      turn('wait1', 2, { status: 'waiting', started_at: NOW - 600, ended_at: null, seconds: 600, estimate_seconds: 3600 }),
    ],
    questions: [],
  }, [topic('run1', 1, '在做'), topic('wait1', 2, '等你')], undefined, NOW, NOW - 2 * H);

  assert.equal(liveOnlyModel.plans.find((p) => p.key === 'run1')?.plan, 0, '在跑轮次不计入预计合计');
  assert.equal(liveOnlyModel.plans.find((p) => p.key === 'wait1')?.plan, 0, '等你轮次不计入预计合计');
  const liveSum = planSummary(liveOnlyModel);
  assert.deepEqual([liveSum.rows.length, liveSum.over.length, liveSum.under.length, liveSum.within.length, liveSum.underSec], [0, 0, 0, 0, 0]);
  assert.deepEqual(liveSum.never.map((l) => l.key), [], '未结束的带预估话题不得误落进无预估话题');
  assert.deepEqual(liveSum.inProgress.map((l) => l.key), ['run1', 'wait1']);

  // 2. 同一话题第 1 轮已结束（在预计内）+ 第 2 轮正在跑（预计 60 分、才跑 10 分）：只比较已结束的第 1 轮，不被第 2 轮拉成提前
  const mixedModel = buildReport({
    project_key: 'mixed',
    turns: [
      turn('t1', 1, { status: 'done', e: NOW - 2 * H, seconds: 2000, estimate_seconds: 1800, head: '第一轮收口。' }),
      turn('t1', 1, { status: 'running', started_at: NOW - 600, ended_at: null, seconds: 600, estimate_seconds: 3600, head: '第二轮进行中。' }),
      turn('t2', 2, { status: 'done', e: NOW - H, seconds: 4200, estimate_seconds: 1800, head: '确实超出。' }),
      turn('t3', 3, { status: 'done', e: NOW - H, seconds: 300, estimate_seconds: null }),
      turn('t4', 4, { status: 'running', started_at: NOW - 600, ended_at: null, seconds: 600, estimate_seconds: 3600 }),
    ],
    questions: [],
  }, [
    topic('t1', 1, '在做'),
    topic('t2', 2, '做完'),
    topic('t3', 3, '做完'),
    topic('t4', 4, '在做'),
  ], undefined, NOW, NOW - 4 * H);

  const t1Plan = mixedModel.plans.find((p) => p.key === 't1');
  assert.deepEqual([t1Plan?.plan, t1Plan?.act], [1800, 2000], '仅累加已结束轮次的预计与实际');
  const mixedSum = planSummary(mixedModel);
  assert.deepEqual(mixedSum.over.map((r) => r.lane.key), ['t2']);
  assert.deepEqual(mixedSum.within.map((r) => r.lane.key), ['t1']);
  assert.deepEqual(mixedSum.under.map((r) => r.lane.key), [], '在跑轮次不得被算成提前');
  assert.deepEqual(mixedSum.never.map((l) => l.key), ['t3']);
  assert.deepEqual(mixedSum.inProgress.map((l) => l.key), ['t4']);
  assert.equal(mixedSum.within[0].worst?.n, 1, 'worst 只能来自已结束轮次');
});

test('ProjectReport 预计 vs 实际结构契约：去掉重复灰框卡与 T 号文字墙，保留可点击直达与折叠行', () => {
  const rep = readFileSync(join(CV, 'ProjectReport.tsx'), 'utf8');
  assert.doesNotMatch(rep, /className="rpt-it"|className="rpt-pv2"|超出 <b>|提前 <b>/u, '不得回潮旧三灰框卡或重复对比条');
  assert.match(rep, /data-testid="pva-summary"/u);
  assert.match(rep, /data-testid="pva-explain"[^>]*>\{PLAN_EXPLAIN\}/u);
  assert.match(rep, /<Link[\s\S]*?to=\{`\/topics\/\$\{encodeURIComponent\(r\.lane\.key\)\}`\}[\s\S]*?data-testid="pva-row"/u);
  assert.match(rep, /data-testid=\{testId\}/u);
  assert.match(rep, /testId="pva-fold-more"/u);
  assert.match(rep, /testId="pva-fold-never"/u);
  assert.match(rep, /<Link[\s\S]*?to=\{`\/topics\/\$\{encodeURIComponent\(l\.key\)\}`\}[\s\S]*?data-testid="pva-never-row"/u);
});
