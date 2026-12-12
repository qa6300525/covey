// 手机的「话题」页（T1022，client/src/cv/topicsList.ts）：底部标签「话题」打开的一整页，列全部话题（专项里的也在），
// 先是要你处理、在做两组（和侧栏、看板同一口径），再是其余按最近；筛选和搜索。跑：npm run test:topics
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FILTERS, LAYOUTS, matches, recentSub, splitActRows, topicsView } from '../client/src/cv/topicsList.ts';

const topic = (key, n, tone, extra = {}) => ({ key, kind: 'topic', number: n, title: `话题${n}`, tone, state: tone, unseen: false, latest: '', updated_at: 1000 + n, project_key: null, ...extra });
const projects = [{ key: 'p1', title: '账单专项', avatar: 'fox', status_reason: '', updated_at: 900 }];
const waiting = topic('k7', 7, 'waiting', { title: '给 demo-app 加登录页' });
const stopped = topic('k5', 5, 'stopped', { latest_failure: { title: '额度用完了；换个模型' } });
const running = topic('k8', 8, 'running', { progress: { phase: '跑全量测试' } });
const inProject = topic('k9', 9, 'done', { project_key: 'p1', latest: '**结论**：邮件模板做完了', updated_at: 2000 });
const result = topic('k3', 3, 'result', { unseen: true, latest: '压测报告写好了', updated_at: 1500 });
const old = topic('k2', 2, 'done', { updated_at: 10 });
const butler = { key: 'b0', kind: 'butler', number: null, title: '管家', tone: 'idle', state: 'idle', unseen: false, updated_at: 990 };
const snap = { projects, questions: [{ topic_key: 'k7', state: 'open', asked_at: 800, questions: [{ question: '登录后跳到哪？' }] }], topics: [waiting, stopped, running, inProject, result, old, butler] };
const a = { waiting: [waiting], stopped: [stopped], stuck: [], projects: [], proposals: [] };
const toneOf = (t) => t.tone;
const wordOf = (t) => ({ done: '做完', result: '有结果', running: '在做', waiting: '等你', stopped: '停住了' })[t.tone] ?? '';
const view = (filter = 'all', q = '') => topicsView(snap, a, [running], filter, q, toneOf, wordOf);

test('全部：要你处理 → 在做 → 其余话题（按最近），每个普通话题只出现一次，专项里的也在', () => {
  const v = view();
  assert.deepEqual(v.sections.map((s) => s.key), ['act', 'running', 'recent']);
  assert.deepEqual(v.sections[0].rows.map((r) => r.key), ['k7', 'k5']);
  assert.deepEqual(v.sections[1].rows.map((r) => r.key), ['k8']);
  assert.deepEqual(v.sections[2].rows.map((r) => r.key), ['k9', 'k3', 'k2'], '按最近活动排；管家不在其余话题里');
  const all = v.sections.flatMap((s) => s.rows.map((r) => r.key));
  assert.equal(new Set(all).size, all.length);
  assert.equal(v.sections[2].label, '其余话题');
});

test('数：全部是普通话题的个数，要你处理和看板同一口径，有结果是做完还没看的', () => {
  assert.deepEqual(view().counts, { all: 6, act: 2, running: 1, result: 1, groups: 0 });
});

test('第二行：要你处理写要你定什么、停在哪；其余话题写状态词 · 专项 · 最新一句（去掉 Markdown 记号）', () => {
  const by = Object.fromEntries(view().sections.flatMap((s) => s.rows).map((r) => [r.key, r]));
  assert.equal(by.k7.sub, '要你定：登录后跳到哪？');
  assert.equal(by.k5.sub, '停住了：额度用完了');
  assert.equal(by.k8.sub, '跑全量测试');
  assert.equal(by.k9.sub, '做完 · 账单专项 · 结论：邮件模板做完了');
  assert.equal(by.k3.sub, '有结果 · 压测报告写好了');
  assert.equal(by.k3.unseen, true);
  assert.equal(by.k8.at, undefined, '在做的右边不写时间');
  assert.equal(by.k9.to, '/topics/k9');
});

test('筛选：要你处理、在做、有结果各只出一组；空了也出组（页面写一句没有）', () => {
  assert.deepEqual(view('act').sections.map((s) => [s.key, s.rows.length]), [['act', 2]]);
  assert.deepEqual(view('running').sections.map((s) => [s.key, s.rows.length]), [['running', 1]]);
  assert.deepEqual(view('result').sections.map((s) => s.rows.map((r) => r.key)), [['k3']]);
  const none = topicsView(snap, { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, [], 'act', '', toneOf, wordOf);
  assert.deepEqual(none.sections.map((s) => [s.key, s.rows.length]), [['act', 0]]);
  assert.deepEqual(FILTERS.map((f) => f.label), ['全部', '要你处理', '在做', '有结果', '群聊']);
});

test('没有要你处理和在做时，只有一组「全部话题」', () => {
  const v = topicsView({ ...snap, topics: [old, inProject] }, { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, [], 'all', '', toneOf, wordOf);
  assert.deepEqual(v.sections.map((s) => [s.key, s.label]), [['recent', '全部话题']]);
});

test('搜索：标题里的字或 T 号（t9、T9、9 都算），只出一组「找到的话题」，不看筛选', () => {
  assert.deepEqual(view('running', '登录').sections.map((s) => [s.key, s.rows.map((r) => r.key)]), [['found', ['k7']]]);
  assert.deepEqual(view('all', 'T9').sections[0].rows.map((r) => r.key), ['k9']);
  assert.ok(matches(inProject, 't9') && matches(inProject, '9') && matches(inProject, '话题'));
  assert.ok(!matches(inProject, 'T19'));
  assert.equal(view('all', '   ').sections.length, 3, '只有空格不算搜索');
});

test('recentSub：没有专项、没有最新一句时只写状态词', () => {
  assert.equal(recentSub(old, projects, '做完'), '做完');
});

// v61 群里的话题（UI 拍板 U36，样张 A）：不进其余话题，「群聊」一节一个群一行；筛选“群聊”按群分组；?group= 只看一个群
const chatA = { key: 'c_aaaaaaaaaa', space: 'team', name: '评测对齐群', open_url: 'https://applink.feishu.cn/client/chat/open?openChatId=oc_x' };
const chatB = { key: 'c_bbbbbbbbbb', space: 'external', name: '' };
const gWait = topic('g12', 12, 'waiting', { chat: chatA, started_by: { by: 'owner' }, ops: ['seen', 'topic_pin'], updated_at: 3000 });
const gRun = topic('g11', 11, 'running', { chat: chatA, started_by: { by: 'owner' }, updated_at: 2900 });
const gDone = topic('g13', 13, 'result', { chat: chatB, started_by: { by: 'member', name: '张三' }, unseen: true, latest: '改成 8 个进程', updated_at: 2800 });
const gSnap = { ...snap, topics: [...snap.topics, gWait, gRun, gDone] };
const gAsks = { ...a, waiting: [waiting, gWait] };
const gView = (filter = 'all', q = '', group = '') => topicsView(gSnap, gAsks, [running, gRun], filter, q, toneOf, wordOf, group);

test('v61 全部：群里的话题在「群聊」一节（一个群一行，要紧的群在前），不进其余话题；要你处理、在做里照样有、第二行先写群名', () => {
  const v = gView();
  assert.deepEqual(v.sections.map((s) => s.key), ['act', 'running', 'groups', 'recent']);
  const groups = v.sections[2].rows;
  assert.deepEqual(groups.map((r) => [r.kind, r.title, r.to]), [
    ['group', '评测对齐群', '/topics?group=c_aaaaaaaaaa'], ['group', '群聊', '/topics?group=c_bbbbbbbbbb']]);
  assert.equal(groups[0].tone, 'waiting');
  assert.equal(groups[0].sub, 'T12 等你 · T11 在做');
  assert.equal(groups[1].sub, 'T13 有结果 张三发起');
  assert.ok(groups[1].unseen);
  assert.ok(!v.sections[3].rows.some((r) => r.key.startsWith('g')), '群话题不在其余话题里');
  const act = Object.fromEntries(v.sections[0].rows.map((r) => [r.key, r]));
  assert.equal(act.g12.sub, '# 评测对齐群 · 在等你');
  assert.equal(v.counts.groups, 3);
});

test('v61 筛选“群聊”：一个群一组，组里按最近；?group= 只看那个群，不管筛选和搜索', () => {
  const v = gView('groups');
  assert.deepEqual(v.sections.map((s) => [s.key, s.group, s.label, s.rows.map((r) => r.key)]), [
    ['group', 'c_aaaaaaaaaa', '评测对齐群', ['g12', 'g11']], ['group', 'c_bbbbbbbbbb', '群聊', ['g13']]]);
  const one = gView('act', 'xx', 'c_bbbbbbbbbb');
  assert.deepEqual(one.sections.map((s) => [s.label, s.rows.map((r) => r.key)]), [['群聊', ['g13']]]);
  assert.equal(one.sections[0].rows[0].sub, '有结果 · # 群聊 · 张三发起 · 改成 8 个进程');
});

test('v61 没有群话题时和以前一样：没有「群聊」一节', () => {
  assert.ok(!view().sections.some((s) => s.key === 'groups'));
});

test('按专项分组：其余话题一个专项一节（节里第二行不再写专项名），不在专项里的收进最后的「独立话题」', () => {
  const p2 = { key: 'p2', title: '发布专项', avatar: 'owl', status_reason: '', updated_at: 950 };
  const inP2 = topic('k4', 4, 'done', { project_key: 'p2', updated_at: 3000 });
  const lost = topic('k6', 6, 'done', { project_key: 'gone', updated_at: 2500 });
  const g = { ...snap, projects: [...projects, p2], topics: [...snap.topics, inP2, lost] };
  const v = topicsView(g, a, [running], 'all', '', toneOf, wordOf, '', { layout: 'project' });
  assert.deepEqual(v.sections.map((s) => [s.key, s.label]), [['act', '要你处理'], ['running', '在做'], ['project', '发布专项'], ['project', '账单专项'], ['loose', '独立话题']],
    '专项按最近一个话题的动静排；专项已经不在了的话题算独立话题');
  const by = Object.fromEntries(v.sections.map((s) => [s.group ?? s.key, s.rows.map((r) => r.key)]));
  assert.deepEqual(by.p1, ['k9']);
  assert.deepEqual(by.loose, ['k6', 'k3', 'k2']);
  assert.equal(v.sections[3].rows[0].sub, '做完 · 结论：邮件模板做完了', '节标题已经是专项名');
  const ordered = topicsView(g, a, [running], 'all', '', toneOf, wordOf, '', { layout: 'project', projectOrder: ['p1', 'p2'] });
  assert.deepEqual(ordered.sections.filter((s) => s.key === 'project').map((s) => s.group), ['p1', 'p2'], '跟侧栏拖出来的专项顺序');
  const flat = topicsView(g, a, [running], 'all', '', toneOf, wordOf, '', { layout: 'flat' });
  assert.deepEqual(flat.sections.map((s) => s.key), ['act', 'running', 'recent']);
  assert.deepEqual(LAYOUTS.map((l) => l.key), ['project', 'flat']);
});

test('其余话题按侧栏「话题排序」排：编号倒序、编号正序和最近活动都认，没给时照旧按最近', () => {
  const keys = (sort) => topicsView(snap, a, [running], 'all', '', toneOf, wordOf, '', { layout: 'flat', sort }).sections.at(-1).rows.map((r) => r.key);
  assert.deepEqual(keys('number_desc'), ['k9', 'k3', 'k2']);
  assert.deepEqual(keys('number_asc'), ['k2', 'k3', 'k9']);
  assert.deepEqual(keys('recent'), ['k9', 'k3', 'k2']);
  assert.deepEqual(keys(undefined), ['k9', 'k3', 'k2']);
  const none = topicsView({ ...snap, topics: [old] }, { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, [], 'all', '', toneOf, wordOf, '', { layout: 'project' });
  assert.deepEqual(none.sections.map((s) => [s.key, s.label]), [['loose', '全部话题']], '没有专项也没有别的组时只一节「全部话题」');
});

test('话题页三层分层：splitActRows 拆待拍板与报错停住，有结果筛选拆已生效可用与排队上线中并带阶段和 held 数', () => {
  const actSec = view('act').sections[0];
  const split = splitActRows(actSec.rows);
  assert.deepEqual(split.decide.map((r) => r.key), ['k7']);
  assert.deepEqual(split.error.map((r) => r.key), ['k5']);

  const rLive = topic('rl1', 31, 'result', {
    unseen: true, updated_at: 2600, latest: '已生效',
    delivery_state: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'live', phase: '已生效', measured: true },
  });
  const rShip = topic('rs1', 32, 'result', {
    unseen: true, updated_at: 2550, latest: '自动测试中',
    delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'releasing', phase: '自动测试中', measured: true },
  });
  const rHeld = topic('rs2', 33, 'result', {
    unseen: true, updated_at: 2500, latest: '暂停',
    delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'held', phase: '自动上线暂停', measured: false, held: true },
  });
  const rSnap = { ...snap, topics: [...snap.topics, rLive, rShip, rHeld] };
  const rv = topicsView(rSnap, a, [running], 'result', '', toneOf, wordOf);
  assert.equal(rv.counts.result, 4);
  assert.deepEqual(rv.sections.map((s) => [s.key, s.label, s.heldCount ?? 0, s.rows.map((r) => r.key)]), [
    ['result_live', '已生效可用', 0, ['rl1']],
    ['result_shipping', '排队上线中', 1, ['rs2', 'rs1']],
    ['result_other', '其余结果', 0, ['k3']],
  ]);
  const heldRow = rv.sections[1].rows.find((r) => r.key === 'rs2');
  assert.equal(heldRow?.deliveryPhase, '自动上线暂停');
  assert.equal(heldRow?.deliveryHeld, true);
  assert.equal(heldRow?.deliveryMeasured, false);
  assert.match(heldRow?.deliveryTip ?? '', /按话题自述，非本机实测/u);
  // M3：全量均无 delivery_state 时照旧平铺一节 recent，不硬猜已生效
  assert.deepEqual(view('result').sections.map((s) => [s.key, s.rows.map((r) => r.key)]), [['recent', ['k3']]]);
});
