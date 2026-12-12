// 侧栏已读失败话题自动静默退场单测：验证未看保红点、看过同轮静默退场、新失败重返红点、
// 同专项更新话题接管退场、稳定排序不抖动，以及保留状态标与快捷重跑入口。
// 跑：npm run test:side-retire
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  activeStoppedKeys,
  isLiveTopic,
  projectGroupCounts,
  quickRerunAction,
  resolveRetiredStoppedKeys,
  retireProjectGroupCounts,
  selectGroupTopics,
  stoppedFailureSig,
} from '../client/src/cv/sideGroupTopics.ts';
import { sortSideTopics } from '../client/src/cv/sidePrefs.ts';

const readCv = (name) => readFileSync(new URL(`../client/src/cv/${name}`, import.meta.url), 'utf8');

const NOW = 1_765_000_000;

function mkTopic(key, number, extra = {}) {
  return {
    key,
    kind: 'topic',
    number,
    title: `话题 ${key}`,
    project_key: null,
    state: '停住了',
    tone: 'stopped',
    board: 'stopped',
    unseen: false,
    round: 2,
    latest_job_id: '4201',
    latest_key: 'turn:2',
    started_at: NOW - 3600,
    updated_at: NOW - 600,
    harness: 'claude',
    model: 'opus',
    latest: '命令执行失败',
    latest_role: 'agent',
    context: null,
    running: null,
    ...extra,
  };
}

test('已读失败话题静默退场：未看保持高优红点，打开看过同轮后自动退到普通区，再次失败立即重返红点', () => {
  const unreadFail = mkTopic('t-unread', 1601, { round: 2, latest_job_id: '5001' });
  const readFail = mkTopic('t-read', 1602, { round: 3, latest_job_id: '5002' });
  const rawStopped = new Set(['t-unread', 't-read']);
  const qKeys = new Set();

  // 1. 都没看过时：均留在高优红点区
  const noneRetired = resolveRetiredStoppedKeys([unreadFail, readFail], rawStopped, {}, { qKeys });
  assert.equal(noneRetired.size, 0);
  assert.equal(isLiveTopic(unreadFail, rawStopped, qKeys, true, noneRetired), true);
  assert.equal(isLiveTopic(readFail, rawStopped, qKeys, true, noneRetired), true);

  // 2. 用户点开看过 t-read 当前这一轮失败：t-read 静默退场，t-unread 仍留在高优提醒
  const seenMap = { 't-read': stoppedFailureSig(readFail) };
  const retired = resolveRetiredStoppedKeys([unreadFail, readFail], rawStopped, seenMap, { qKeys });
  assert.equal(retired.has('t-read'), true, '看过的失败话题应自动静默退场');
  assert.equal(retired.has('t-unread'), false, '没看过的失败话题必须保留高优提醒');

  const alertStopped = activeStoppedKeys(rawStopped, retired);
  assert.deepEqual([...alertStopped], ['t-unread']);
  assert.equal(isLiveTopic(readFail, alertStopped, qKeys, true, retired), false, '退场失败话题不再占 hotKeys');
  assert.equal(isLiveTopic(unreadFail, alertStopped, qKeys, true, retired), true);

  // 3. t-read 重跑后新一轮再次失败（round / latest_job_id 变化）：旧已读签名失效，立刻重返高优红点
  const refailed = mkTopic('t-read', 1602, { round: 4, latest_job_id: '5099', updated_at: NOW - 10 });
  const retiredAfterRefail = resolveRetiredStoppedKeys([unreadFail, refailed], rawStopped, seenMap, { qKeys });
  assert.equal(retiredAfterRefail.has('t-read'), false, '再次失败后签名变化，必须重新提醒');
});

test('同专项更新话题接管：仅当旧失败早于接管话题开工时才静默退场；并行老话题刚发生且未看的新失败绝不静默退场', () => {
  const oldFail = mkTopic('p1-old-fail', 1610, { project_key: 'p1', started_at: NOW - 7200, updated_at: NOW - 3600 });
  const newerRun = mkTopic('p1-new-run', 1615, {
    project_key: 'p1',
    state: '在做',
    tone: 'running',
    board: '',
    started_at: NOW - 1200,
    running: { started_at: NOW - 1200, step_label: '构建', step_kind: 'command', plan_done: 1, plan_total: 3 },
  });
  const looseFail = mkTopic('loose-fail', 1611, { project_key: null, started_at: NOW - 7000, updated_at: NOW - 3000 });
  const looseNewer = mkTopic('loose-new', 1620, { project_key: null, state: '做完', tone: 'done', board: '', started_at: NOW - 100 });
  const p2Fail = mkTopic('p2-fail', 1612, { project_key: 'p2', started_at: NOW - 5000, updated_at: NOW - 3000 });
  const p2Cancelled = mkTopic('p2-cancel', 1618, { project_key: 'p2', state: '已停止', tone: 'cancelled', board: '', started_at: NOW - 200 });

  // 反例：同专项并行老话题 p3-fresh-fail 在 30 秒前刚失败（晚于 p3-parallel-run 两小时前开工），从未点开看过，绝不能被静默退场
  const freshFail = mkTopic('p3-fresh-fail', 1610, { project_key: 'p3', started_at: NOW - 86400, updated_at: NOW - 30 });
  const parallelRun = mkTopic('p3-parallel-run', 1615, {
    project_key: 'p3',
    state: '在做',
    tone: 'running',
    board: '',
    started_at: NOW - 7200,
    updated_at: NOW - 5,
    running: { started_at: NOW - 7200, step_label: '构建', step_kind: 'command', plan_done: 1, plan_total: 3 },
  });
  // 边界：同秒发生（failAt === takeoverStartAt）与缺少 started_at 均保守不退场
  const sameSecFail = mkTopic('p4-same-sec', 1610, { project_key: 'p4', started_at: NOW - 5000, updated_at: NOW - 1000 });
  const sameSecTakeover = mkTopic('p4-new', 1615, { project_key: 'p4', state: '做完', tone: 'done', board: '', started_at: NOW - 1000 });
  const noStartFail = mkTopic('p5-fail', 1610, { project_key: 'p5', started_at: NOW - 5000, updated_at: NOW - 3000 });
  const noStartTakeover = mkTopic('p5-new', 1615, { project_key: 'p5', state: '做完', tone: 'done', board: '', started_at: null });

  const all = [
    oldFail, newerRun, looseFail, looseNewer, p2Fail, p2Cancelled,
    freshFail, parallelRun, sameSecFail, sameSecTakeover, noStartFail, noStartTakeover,
  ];
  const rawStopped = new Set(['p1-old-fail', 'loose-fail', 'p2-fail', 'p3-fresh-fail', 'p4-same-sec', 'p5-fail']);
  const retired = resolveRetiredStoppedKeys(all, rawStopped, {}, { qKeys: new Set() });

  assert.equal(retired.has('p1-old-fail'), true, '旧失败早于新话题开工时应自动静默退场');
  assert.equal(retired.has('loose-fail'), false, '无专项的独立失败话题不因其他独立话题误退场');
  assert.equal(retired.has('p2-fail'), false, '同专项仅出现手动取消话题不算有效接管');
  assert.equal(retired.has('p3-fresh-fail'), false, '并行老话题在接管话题开工后才刚发生的新失败，未看前绝不静默退场');
  assert.equal(retired.has('p4-same-sec'), false, '失败时刻不早于接管开工时刻时保守不退场');
  assert.equal(retired.has('p5-fail'), false, '接管话题缺少开工时间时不盲目退场');

  // p3-fresh-fail 保留在高优区且专项计数不扣除；待用户点开看过后再按已看签名正常退场
  const alertStopped = activeStoppedKeys(rawStopped, retired);
  assert.equal(isLiveTopic(freshFail, alertStopped, new Set(), true, retired), true, '新失败须留在高优区');
  const p3Base = projectGroupCounts([freshFail, parallelRun], undefined, rawStopped, new Set(), true);
  assert.equal(retireProjectGroupCounts(p3Base, [freshFail, parallelRun], retired, new Set(), true).stopped, 1);
  const seenFresh = resolveRetiredStoppedKeys(all, rawStopped, { 'p3-fresh-fail': stoppedFailureSig(freshFail) }, { qKeys: new Set() });
  assert.equal(seenFresh.has('p3-fresh-fail'), true, '用户实际点开看过新失败后仍可正常静默退场');

  // 专项分组停住计数与看板口径保持一致，不再扣除已退场失败（退场仅影响列表排序下沉与高优红点）
  const baseCounts = projectGroupCounts([oldFail, newerRun], undefined, rawStopped, new Set(), true);
  assert.equal(baseCounts.stopped, 1);
  const retiredCounts = retireProjectGroupCounts(baseCounts, [oldFail, newerRun], retired, new Set(), true);
  assert.equal(retiredCounts.stopped, 1, '侧栏专项分组停住数须与看板口径对齐，不扣除退场话题');
  assert.equal(retiredCounts.running, 1);
});

test('退场失败话题在普通区稳定排序且不破坏运行中话题心跳稳定度', () => {
  const waiting = mkTopic('t-wait', 1601, { state: '等你', tone: 'waiting', board: 'waiting' });
  const activeFail = mkTopic('t-fail-active', 1602, { updated_at: NOW - 500 });
  const run1 = mkTopic('t-run-1', 1603, {
    state: '在做', tone: 'running', board: '',
    running: { started_at: NOW - 400, step_label: 'a', step_kind: 'read', plan_done: 1, plan_total: 3 },
    updated_at: NOW - 50,
  });
  const run2 = mkTopic('t-run-2', 1604, {
    state: '在做', tone: 'running', board: '',
    running: { started_at: NOW - 200, step_label: 'b', step_kind: 'edit', plan_done: 1, plan_total: 3 },
    updated_at: NOW - 10,
  });
  const retiredFail = mkTopic('t-fail-retired', 1605, { updated_at: NOW - 20 });
  const done = mkTopic('t-done', 1606, { state: '做完', tone: 'done', board: '', updated_at: NOW - 80 });

  const qKeys = new Set(['t-wait']);
  const retired = new Set(['t-fail-retired']);
  const alertStopped = new Set(['t-fail-active']);
  const items = [done, retiredFail, run1, activeFail, run2, waiting];

  const sorted0 = sortSideTopics(items, 'status', { qKeys, stoppedKeys: alertStopped, retiredStoppedKeys: retired });
  assert.deepEqual(
    sorted0.map((t) => t.key),
    ['t-wait', 't-fail-active', 't-run-2', 't-run-1', 't-fail-retired', 't-done'],
    '退场失败话题应排到普通区（运行中之后），未看失败话题仍紧跟等你',
  );

  // 模拟运行中话题心跳刷新 updated_at：排序完全不变
  const tickItems = items.map((t) => (
    t.key === 't-run-1' ? { ...t, updated_at: NOW + 999 } : t
  ));
  const sorted1 = sortSideTopics(tickItems, 'status', { qKeys, stoppedKeys: alertStopped, retiredStoppedKeys: retired });
  assert.deepEqual(sorted1.map((t) => t.key), sorted0.map((t) => t.key), '心跳刷新时稳定排序不得抖动');

  // 放进 selectGroupTopics 时退场失败话题归入普通区，activeOnly 模式下折叠进隐藏静默数
  const hotKeys = new Set(sorted0.filter((t) => isLiveTopic(t, alertStopped, qKeys, true, retired)).map((t) => t.key));
  assert.equal(hotKeys.has('t-fail-retired'), false);
  const sel = selectGroupTopics({ ordered: sorted0, hotKeys, activeOnly: true });
  assert.equal(sel.shown.some((t) => t.key === 't-fail-retired'), false);
  assert.equal(sel.hiddenCalmCount, 2);
});

test('快捷重跑助手解析与侧栏/移动端接线：保留原停住状态标并提供一键重跑', () => {
  const canTopic = mkTopic('t-ok', 1630, {
    latest_job_id: '7890',
    latest_failure: {
      title: '命令超时',
      actions: ['continue', 'retry'],
      labels: { continue: '检查并继续', retry: '现在重试' },
    },
  });
  const act = quickRerunAction(canTopic);
  assert.deepEqual(act, {
    payload: { job_id: '7890', action: 'continue' },
    label: '检查并继续',
  });

  // 老快照或精简失败对象缺少 actions 数组时，安全回落到默认“检查并继续”，不抛 TypeError
  const partialFailure = mkTopic('t-partial-fail', 1633, {
    latest_job_id: '7892',
    latest_failure: { title: '构建超时' },
  });
  assert.deepEqual(quickRerunAction(partialFailure), {
    payload: { job_id: '7892', action: 'continue' },
    label: '检查并继续',
  });

  // 缺少 job_id 或无恢复权限时返回 null
  assert.equal(quickRerunAction(mkTopic('t-nojob', 1631, { latest_job_id: '' })), null);
  assert.equal(
    quickRerunAction(mkTopic('t-member', 1632, { latest_job_id: '7891', chat: { id: 'g1', name: '群', left: true } })),
    null,
  );

  const sidebar = readCv('Sidebar.tsx');
  const sideMenu = readCv('SideMenu.tsx');
  assert.match(sidebar, /resolveRetiredStoppedKeys/u, 'Sidebar 须接入已读/接管失败话题静默退场');
  assert.match(sidebar, /quickRerunAction/u, 'Sidebar 话题行须提供快捷重跑入口');
  assert.match(sideMenu, /quickRerunAction/u, 'SideMenu 右键与更多菜单须提供快捷重跑入口');
});
